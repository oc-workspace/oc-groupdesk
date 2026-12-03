#!/usr/bin/env python3
"""Local Mac installation inspection, resumable setup and data-preserving upgrade."""
import argparse
import contextlib
import datetime
import fcntl
import hashlib
import importlib.util
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

BUNDLE = Path(__file__).resolve().parent.parent

def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

c = load("gd_setup_cleanup", BUNDLE / "distribution/macos-cleanup.py")
m = load("gd_setup_manage", BUNDLE / "distribution/manage-macos.py")
fail = c.fail
BASE_FILES = ("config/app.env", "config/runtime.env", "instance.json")

def version():
    for name in ("RUNTIME-MANIFEST.json", "PACKAGE-MANIFEST.json"):
        p = BUNDLE / name
        if p.exists():
            return json.loads(p.read_text())["version"]
    return "development"

def hashes(root, names):
    return {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in names}

def seal_stage(stage, target):
    c.owned(stage, directory=True, private=True)
    m.json_write(stage / "setup-intent.json", {"format": 1, "mode": "macos-native-setup",
        "target": str(target), "phase": "prepared", "files": hashes(stage, BASE_FILES)})

def record_ready(root):
    p = root / "installation.json"
    value = json.loads(p.read_text()) if p.exists() else {}
    value.update(format=1, target=str(root), phase="ready", installed_version=version())
    m.json_write(p, value)

def stage_info(stage, target):
    c.owned(stage, directory=True, private=True)
    c.tree_bytes(stage, strict=True)
    p = stage / "setup-intent.json"
    c.owned(p, private=True)
    value = json.loads(p.read_text())
    if value.get("format") != 1 or value.get("mode") != "macos-native-setup" or value.get("target") != str(target):
        fail("找到无法确认归属的安装准备文件，已保留，请先让维护人员检查。")
    for name in ("data/postgres", "data/files"):
        if (stage / name).exists() and any((stage / name).rglob("*")):
            fail("准备目录里已有数据，不能当作安装残留处理。已保留，请联系维护人员。")
    if value.get("phase") == "prepared":
        if value.get("files") != hashes(stage, BASE_FILES):
            fail("安装准备文件已经变化，已保留，暂不接续。")
        # Prepared setup has no database or user files: initialization must precede first launch.
        for name in ("data/postgres", "data/files"):
            if any((stage / name).rglob("*")):
                fail("准备目录里已有数据，暂不自动接续或清理。")
    return value

def partial_shape(root):
    c.owned(root, directory=True, private=True)
    c.tree_bytes(root, strict=True)
    if any(p.name not in c.ALLOWED for p in root.iterdir()):
        fail("这个文件夹里还有不认识的内容。已保留所有文件，暂不继续安装。")
    # Never classify a damaged or unrecognised database as installation rubbish.
    pg = root / "data/postgres"
    files = root / "data/files"
    if pg.exists() and any(pg.iterdir()) and not (pg / "PG_VERSION").exists():
        fail("发现尚不能识别的数据库文件，不能当作安装垃圾删除。请保留现状，从备份恢复或联系维护人员。")
    if (pg / "PG_VERSION").exists() and (pg / "PG_VERSION").read_text().strip() != "16":
        fail("这个数据库版本不能直接升级，资料已保留，需要先安排兼容迁移。")
    return root

def recoverable_metadata(root):
    runtime = root / "config/runtime.env"
    app = root / "config/app.env"
    for p in (runtime, app):
        c.owned(p, private=True)
    r, e = m.env_read(runtime), m.env_read(app)
    url = urlsplit(e.get("DATABASE_URL", ""))
    project = e.get("INSTANCE_LABEL", "")
    import re
    if r.get("INSTANCE_ROOT") != str(root) or e.get("DATA_DIR") != str(root / "data/files") or not re.fullmatch(r"gd-[a-z0-9][a-z0-9-]{0,36}", project) or url.hostname != "127.0.0.1" or url.path != "/groupdesk" or url.port != int(r["PG_PORT"]):
        fail("旧配置的资料位置不一致，已保留，不能自动修复。")
    for key in ("MODEL_ENCRYPTION_KEY", "BOT_API_TOKEN", "ADMIN_USERNAME"):
        if not e.get(key):
            fail("旧配置缺少必要信息，不能用新密码或新密钥冒充恢复。")
    return {"format": 1, "mode": "macos-native", "project": project,
            "app_port": int(r["APP_PORT"]), "pg_port": int(r["PG_PORT"]),
            "isolated": r.get("ISOLATED") == "true", "created": "recovered"}
    
def inspect(target):
    root = c.plain_path(target)
    if root in (Path("/"), c.HOME) or root in c.HOME.parents or root == BUNDLE or root in BUNDLE.parents:
        fail("这不是可安装的独立资料位置。")
    stages = []
    if root.parent.exists():
        for p in root.parent.glob("." + root.name + ".install-*"):
            stages.append({"path": str(p), **stage_info(p, root)})
    if not root.exists():
        if len(stages) > 1:
            fail("发现多份未完成的安装，已全部保留。请让维护人员确认应接续哪一份。")
        state = "staged" if stages else "new"
        details = {"stage": stages[0] if stages else None, "instance": False}
    else:
        partial_shape(root)
        marker = root / "instance.json"
        complete = marker.exists() and (root / "config/runtime.env").exists() and (root / "config/app.env").exists()
        missing_dirs = [d for d in ("config", "data", "run", "logs") if not (root / d).exists()]
        if complete:
            recoverable_metadata(root)
            # Missing empty process/log directories can be reconstructed, never configuration keys.
            if missing_dirs:
                recoverable_metadata(root)
                state, details = "repair", {"instance": True, "missing_dirs": missing_dirs}
            else:
                c.binding(root)
                pg = root / "data/postgres/PG_VERSION"
                if pg.exists() and pg.read_text().strip() != "16":
                    fail("这个数据库版本不能直接升级，资料已保留，需要先安排兼容迁移。")
                journal = root / "installation.json"
                value = json.loads(journal.read_text()) if journal.exists() else {}
                if value and value.get("target") != str(root):
                    fail("安装版本记录的位置不一致，暂不继续。")
                if not pg.exists() and (value.get("phase") == "ready" or any((root / "data/files").rglob("*"))):
                    fail("发现以前使用过的资料，但数据库文件不完整。已保留，请从备份恢复，不创建空站点替代。")
                import re
                old = re.search(r"(20\d{6})-r(\d+)$", value.get("installed_version") or "")
                new = re.search(r"(20\d{6})-r(\d+)$", version())
                if old and new and (int(old[1]), int(old[2])) > (int(new[1]), int(new[2])):
                    fail("这份资料已由更新的版本使用，请打开新版App，不直接降级。")
                if pg.exists() and (value.get("phase") != "ready" or value.get("installed_version") != version()):
                    state = "upgrade"
                else:
                    state = "open" if pg.exists() else "continue"
                details = {"instance": True, "installed_version": value.get("installed_version")}
        elif (root / "config/app.env").exists() and (root / "config/runtime.env").exists():
            recoverable_metadata(root)
            state, details = "repair", {"instance": True, "missing_dirs": missing_dirs}
        else:
            # Without a valid database/config binding, existing material is never reset.
            if any(root.rglob("*")):
                if any(p.is_file() for p in root.rglob("*")):
                    fail("旧安装缺少配置，但还有文件。已完整保留；请从备份恢复，不能自动清空重新安装。")
            state, details = "empty", {"instance": False}
    signature = {"target": str(root), "state": state, "details": details, "version": version(), "stages": stages}
    if root.exists():
        st = c.owned(root, directory=True, private=True)
        signature["identity"] = [st.st_dev, st.st_ino]
        signature["files"] = hashes(root, [p for p in (*BASE_FILES, "installation.json") if (root / p).is_file()])
    return {**signature, "plan_hash": c.digest(signature)}

@contextlib.contextmanager
def install_lock(root):
    root.parent.mkdir(parents=True, exist_ok=True)
    path = c.plain_path(root.parent / (".groupdesk-install-" + c.digest(str(root))[:16] + ".lock"))
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        s = os.fstat(fd)
        if s.st_uid != os.getuid() or s.st_mode & 0o077:
            fail("安装锁文件归属不符，暂不继续。")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fail("另一项安装正在处理，请等它完成后再试。")
        yield
    finally:
        os.close(fd)

def backup_location(root):
    p = c.plain_path(root.parent / "GroupDesk 安装恢复副本")
    p.mkdir(mode=0o700, exist_ok=True)
    c.owned(p, directory=True, private=True)
    return p

def image_command(args, password):
    # Native macOS AES-256 image; password is stdin only, never argv/logs/files.
    p = subprocess.run(["/usr/bin/hdiutil", *map(str, args), "-stdinpass"],
                       input=password.encode() + b"\0", stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode:
        fail("加密恢复副本未能完成，暂不升级。原资料保留；请检查可用磁盘空间。")
    return p

@contextlib.contextmanager
def mounted(image, password):
    with tempfile.TemporaryDirectory(prefix="gd-recovery-mount-") as tmp:
        point = Path(tmp).resolve()
        image_command(["attach", image, "-readonly", "-nobrowse", "-mountpoint", point], password)
        try:
            yield point
        finally:
            result = subprocess.run(["/usr/bin/hdiutil", "detach", str(point)],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if result.returncode:
                fail("恢复副本仍挂载着。请在访达中推出它后再继续，资料不会因此删除。")

def verified_mount_files(root, expected):
    files = expected.get("files", expected)
    for name in expected.get("directories", []):
        p = Path(name)
        if p.is_absolute() or ".." in p.parts or not (root / p).is_dir():
            fail("恢复副本缺少必要目录，不使用它替换资料。")
    for name, expected_hash in files.items():
        p = Path(name)
        if p.is_absolute() or ".." in p.parts or hashlib.sha256((root / p).read_bytes()).hexdigest() != expected_hash:
            fail("恢复副本校验未通过，不使用它替换资料。")

def snapshot(root, password):
    if not password or len(password) < 16 or "\0" in password or "\n" in password:
        fail("请设置至少16位的恢复副本密码，资料尚未升级。")
    c.tree_bytes(root, strict=True)
    destination = backup_location(root)
    if shutil.disk_usage(destination).free < c.tree_bytes(root) * 1.1 + 50 * 1024 * 1024:
        fail("磁盘空间不足，暂不升级。请先腾出空间；旧资料保持不变。")
    expected = {"files": hashes(root, [str(p.relative_to(root)) for p in sorted(root.rglob("*")) if p.is_file()]),
                "directories": [str(p.relative_to(root)) for p in sorted(root.rglob("*")) if p.is_dir()]}
    image = destination / ("GroupDesk-升级前-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3) + ".dmg")
    image_command(["create", image, "-srcfolder", root, "-volname", "GroupDesk 恢复副本", "-format", "UDZO", "-encryption", "AES-256"], password)
    image.chmod(0o600)
    with mounted(image, password) as point:
        verified_mount_files(point, expected)
    m.json_write(image.with_suffix(".verification.json"),
                 {"format": 1, "target": str(root), "encrypted": True, "verified": True,
                  "files": len(expected["files"]), "sha256": m.sha(image)})
    return image, expected

def rollback(root, image, password, expected):
    # Build a verified restore first; retain the failed upgrade instead of deleting it.
    with mounted(image, password) as point:
        verified_mount_files(point, expected)
        stage = Path(tempfile.mkdtemp(prefix="." + root.name + ".rollback-", dir=root.parent))
        for name in expected["directories"]:
            (stage / name).mkdir(parents=True, exist_ok=True, mode=0o700)
        for name in expected["files"]:
            src, dest = point / name, stage / name
            dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copy2(src, dest)
        for name in ("config", "data", "data/files", "data/postgres", "run", "logs"):
            (stage / name).mkdir(parents=True, exist_ok=True, mode=0o700)
        verified_mount_files(stage, expected)
    c.binding(root)
    c.stop_instance(root, json.loads((root / "instance.json").read_text()))
    preserved = backup_location(root) / ("未完成升级-" + secrets.token_hex(6))
    os.rename(root, preserved)
    try:
        os.rename(stage, root)
    except OSError:
        os.rename(preserved, root)
        raise
    return preserved

def start(root, backup_password=None):
    args = argparse.Namespace(target=str(root), node_bin=None, postgres_bin=None, workers=False)
    m.up(args)

def perform(target, expected_hash, admin_password_file=None, backup_password=None, port=3110, isolated=False):
    root = c.plain_path(target)
    with install_lock(root):
        p = inspect(root)
        if p["plan_hash"] != expected_hash:
            fail("检测结果已经变化，请重新查看后继续；没有清空旧资料。")
        state = p["state"]
        if state in ("upgrade", "repair") and (root / "data/postgres/PG_VERSION").exists() and (not backup_password or len(backup_password) < 16 or "\0" in backup_password or "\n" in backup_password):
            fail("请先设置至少16位的恢复副本密码，资料和服务尚未变更。")
        if state == "staged":
            stage = Path(p["details"]["stage"]["path"])
            if p["details"]["stage"]["phase"] == "prepared":
                os.rename(stage, root)
            else:
                # Preserve all incomplete files, never rm a possibly useful configuration.
                dest = backup_location(root) / ("未完成准备-" + secrets.token_hex(6))
                os.rename(stage, dest)
                state = "new"
        if state == "empty":
            # Only empty known directories were accepted above; rmdir never deletes contents.
            for d in sorted((p for p in root.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
                d.rmdir()
            root.rmdir()
            state = "new"
        if state == "new":
            m.initialize(argparse.Namespace(target=str(root), node_bin=None, postgres_bin=None,
                admin="admin", admin_password_file=admin_password_file, project="gd-macos",
                port=port, pg_port=0, origin=None, isolated=isolated))
        if state == "repair":
            meta = recoverable_metadata(root)
            marker = root / "instance.json"
            if marker.exists():
                try:
                    current = json.loads(marker.read_text())
                except ValueError:
                    fail("旧安装记录损坏，不能自动覆盖。资料已保留。")
                if current.get("mode") != "macos-native":
                    fail("旧安装记录不属于此程序，已保留。")
            else:
                m.json_write(marker, meta)
            for name in ("config", "data", "data/files", "data/postgres", "run", "logs"):
                (root / name).mkdir(parents=True, exist_ok=True, mode=0o700)
            # Existing data must go through the same safety snapshot as a normal upgrade.
            state = "upgrade" if (root / "data/postgres/PG_VERSION").exists() else "continue"
        backup = None
        if state == "upgrade":
            c.binding(root)
            i = m.Instance(root)
            c.validated_pids(root)
            original_workers = [svc for svc in ("worker", "interaction-worker") if i.service_pid(svc)]
            was_pg = i.pg_running()
            i.pg_start()
            try:
                has_site = i.sql("postgres", "SELECT count(*) FROM pg_database WHERE datname=\'groupdesk\'") != "0"
                if not has_site:
                    journal = json.loads((root / "installation.json").read_text()) if (root / "installation.json").exists() else {}
                    if journal.get("phase") != "configured" or journal.get("installed_version") is not None:
                        fail("原站点数据库缺失，不能创建空站点冒充恢复。旧文件保留，请从备份恢复。")
                    if i.sql("postgres", "SELECT count(*) FROM pg_database WHERE NOT datistemplate AND datname<>\'postgres\'") != "0":
                        fail("站点数据库缺失但还有其他业务库，不能创建空站点替代。资料已保留。")
                for table, condition in (() if not has_site else (("managed_runtime_jobs", "status IN (\'preparing\',\'executing\')"), ("managed_bot_purges", "status=\'processing\'"), ("managed_deletion_cleanups", "status=\'processing\'"))):
                    if i.sql("groupdesk", "SELECT to_regclass(\'public." + table + "\') IS NOT NULL") == "t" and i.sql("groupdesk", "SELECT count(*) FROM " + table + " WHERE " + condition) != "0":
                        fail("站点正在进行清理或维护，请等任务完成后再升级。资料保持不变。")
            except Exception:
                if not was_pg:
                    i.pg_stop()
                raise
            c.stop_instance(root, json.loads((root / "instance.json").read_text()))
            backup, expected = snapshot(root, backup_password)
            try:
                start(root)
            except Exception:
                try:
                    rollback(root, backup, backup_password, expected)
                except Exception:
                    return {"status": "needs_restore", "backup": str(backup), "target": str(root)}
                return {"status": "rolled_back", "backup": str(backup), "target": str(root)}
            # Once background tasks can have effects, never roll back the successful database upgrade.
            restored = m.Instance(root)
            try:
                for svc in original_workers:
                    restored.start_node_service(svc, "server/worker.ts" if svc == "worker" else "server/interactions/templates.ts")
            except Exception:
                return {"status": "ready_tasks_pending", "backup": str(backup), "target": str(root),
                        "origin": m.env_read(root / "config/app.env")["PUBLIC_ORIGIN"]}
        else:
            c.binding(root)
            c.validated_pids(root)
            if not (root / "installation.json").exists() and not (root / "data/postgres/PG_VERSION").exists():
                m.json_write(root / "installation.json", {"format": 1, "target": str(root), "phase": "configured", "installed_version": None})
            start(root)
        return {"status": "ready", "backup": str(backup) if backup else None, "target": str(root),
                "origin": m.env_read(root / "config/app.env")["PUBLIC_ORIGIN"]}

def hidden_password(title, purpose):
    return c.osa("""on run argv
set pw to text returned of (display dialog (item 2 of argv) with title (item 1 of argv) default answer "" with hidden answer buttons {"取消", "继续"} default button 2 cancel button 1)
set repeatedPassword to text returned of (display dialog "请再输入一次，确认没有输错。" with title (item 1 of argv) default answer "" with hidden answer buttons {"取消", "继续"} default button 2 cancel button 1)
if pw is not repeatedPassword then error "两次密码不一致"
return pw
end run""", [title, purpose])

def gui(target):
    app = BUNDLE.parents[2]
    if app.suffix == ".app" and str(app).startswith("/Volumes/"):
        answer = c.dialog("先把App放到电脑里", "请把安装磁盘里的GroupDesk拖到“应用程序”。如果已有旧版，选择替换App文件，资料目录不要删除。\n\n完成后，从“应用程序”打开新版，程序会自动检查旧资料并引导升级。", ("关闭", "打开应用程序文件夹"))
        if answer == "打开应用程序文件夹":
            subprocess.run(["/usr/bin/open", "/Applications"], check=True)
        return
    root = c.plain_path(target)
    if not root.exists():
        candidates = []
        for row in c.read_registry():
            value = row.get("target")
            if isinstance(value, str) and value != str(root) and Path(value).is_dir():
                candidate = c.plain_path(value)
                if (candidate / "instance.json").exists() and candidate not in candidates:
                    candidates.append(candidate)
        if candidates:
            labels = ["继续使用：" + str(path) for path in candidates] + ["创建新的独立站点（保留旧资料）"]
            selected = c.choose("发现之前的GroupDesk资料", "请选择继续使用哪一份。不会自动删除其他安装。", labels)
            if selected not in labels:
                return
            if selected != labels[-1]:
                root = candidates[labels.index(selected)]
    p = inspect(root)
    state = p["state"]
    action = {"new": "开始安装", "empty": "继续安装", "staged": "继续安装",
              "repair": "修复并保留资料", "upgrade": "升级并保留资料",
              "open": "打开 GroupDesk", "continue": "继续安装"}[state]
    message = {"new": "这台电脑的这个位置还没有安装资料。设置管理员密码后，会准备独立的数据库并打开网页。",
               "empty": "上次只建立了空文件夹。会继续安装，不会删除其他位置的文件。",
               "staged": "发现上次未完成的安装。可继续使用已准备好的配置；尚未准备好的文件会完整保留，不会当作垃圾删除。",
               "repair": "发现未完成的安装，已有配置可以核验。会补齐缺少的安装记录或空文件夹，保留密码、Key 和已有资料。发现数据库资料时会先做加密恢复副本。",
               "upgrade": "发现之前使用过的版本。会先停止它并制作、验证本机加密恢复副本，再升级程序并保留数据库、素材和Key配置。升级失败会尝试恢复到升级前的资料状态。",
               "open": "资料和当前版本已经准备好。会启动服务并打开网页，不重新安装或清空资料。",
               "continue": "安装资料已保存。会继续准备数据库并启动服务，不需要重新填写管理员密码。"}[state]
    message += "\n\n资料位置：\n" + str(root) + "\n\n不清理微信、其他软件、其他安装或另存的备份。"
    if c.dialog("GroupDesk · 安装前检查", message, ("返回", action)) != action:
        return
    password_file = None
    needs_admin = state in ("new", "empty") or state == "staged" and p["details"]["stage"]["phase"] != "prepared"
    needs_backup = state in ("upgrade", "repair") and (root / "data/postgres/PG_VERSION").exists()
    backup_password = None
    if needs_backup:
        backup_password = hidden_password("保护升级前的资料", "请设置至少16位的恢复副本密码，并自己妥善保存。\n这个密码用于打开升级前的加密副本，不是登录密码；不会上传或替你保存。")
        if not backup_password:
            return
        if len(backup_password) < 16:
            fail("恢复副本密码需要至少16位，资料尚未升级。")
    with tempfile.TemporaryDirectory(prefix="gd-setup-password-") as tmp:
        if needs_admin:
            password = hidden_password("设置 GroupDesk 管理员密码", "请设置至少16位的管理员密码。以后在本机网页用 admin 和此密码登录。")
            if not password:
                return
            if len(password) < 16:
                fail("管理员密码需要至少16位，尚未开始安装。")
            password_file = Path(tmp) / "password"
            password_file.write_text(password)
            password_file.chmod(0o600)
            password = None
        c.osa('display notification "正在准备，请稍候。完成后会显示结果；现在无需输入代码。" with title "GroupDesk"')
        result = perform(root, p["plan_hash"], password_file, backup_password)
    backup_password = None
    if result["status"] == "needs_restore":
        c.dialog("升级和自动还原尚未完成", "当前资料和加密恢复副本均已保留。请不要反复安装或手动删目录，先联系维护人员。\n\n恢复副本：\n" + result["backup"], ("关闭",))
        return
    if result["status"] == "rolled_back":
        c.dialog("升级未完成，资料已恢复", "已恢复到升级前的资料状态并停止服务。请保留恢复副本和之前的安装包，再联系维护人员。\n\n恢复副本：\n" + result["backup"], ("关闭",))
        return
    if result["status"] == "ready_tasks_pending":
        c.dialog("网页已升级，自动任务尚未全部恢复", "资料和升级前副本都已保留。请联系维护人员恢复原来开启的自动任务，不要反复重新安装。", ("继续",))
    text = "GroupDesk 已准备好，将在浏览器打开。\n\n你的资料保存在：\n" + str(root)
    if result["backup"]:
        text += "\n\n升级前的加密恢复副本：\n" + result["backup"] + "\n请记住你设置的恢复密码。"
    c.dialog("安装或升级已完成", text, ("打开网页",))
    subprocess.run(["/usr/bin/open", result["origin"]], check=True)

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("gui", "inspect", "continue"))
    p.add_argument("--target", required=True)
    p.add_argument("--plan-hash")
    p.add_argument("--admin-password-file")
    p.add_argument("--port", type=int, default=3110)
    p.add_argument("--isolated", action="store_true")
    a = p.parse_args()
    if a.action == "inspect":
        print(json.dumps(inspect(a.target), ensure_ascii=False, indent=2))
    elif a.action == "gui":
        gui(a.target)
    else:
        result = perform(a.target, a.plan_hash, a.admin_password_file, port=a.port, isolated=a.isolated)
        print(json.dumps(result, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        text = str(error) if isinstance(error, c.CleanupError) else "没有清空旧资料。请保留现状，重新打开 App 检查；仍不成功时请联系维护人员。"
        if sys.argv[1:2] == ["gui"]:
            c.dialog("安装没有全部完成", text, ("关闭",))
        else:
            print(text, file=sys.stderr)
        sys.exit(1)

