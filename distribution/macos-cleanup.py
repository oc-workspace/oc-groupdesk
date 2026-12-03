#!/usr/bin/env python3
"""Native Mac cleanup. Only the explicitly identified private instance is removable.
No database credentials are returned by previews or receipts.
"""
import argparse
import datetime
import hashlib
import importlib.util
import json
import os
import plistlib
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

BUNDLE = Path(__file__).resolve().parent.parent
HOME = Path.home().resolve()
SERVICES = ("interaction-worker", "worker", "app")
ALLOWED = {"instance.json", "config", "data", "run", "logs", "restore-validation.json", "installation.json", "setup-intent.json", "robots", "native-robot-recovery"}
KEEP = ["你的微信、微信聊天记录和另外安装的机器人程序",
        "电脑上原有的数据库、Docker、Python 和其他软件",
        "其他 GroupDesk 实例及其资料",
        "你另存的备份、下载的安装包和其他文件",
        "模型服务商那里的账号和 API Key（不会替你注销或撤销）"]

class CleanupError(RuntimeError):
    pass

def fail(message):
    raise CleanupError(message)

def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

def plain_path(value):
    p = Path(value).expanduser().absolute()
    for part in (p, *p.parents):
        if part.is_symlink():
            fail("这个位置包含指向其他目录的链接，暂不清理。请保留现状，让维护人员检查。")
    return p.resolve()

def owned(path, directory=False, private=False):
    s = path.lstat()
    if s.st_uid != os.getuid() or stat.S_ISLNK(s.st_mode):
        fail("这个文件不属于当前电脑用户，或指向了其他位置，暂不清理。")
    if directory and not stat.S_ISDIR(s.st_mode):
        fail("资料位置不是独立文件夹，暂不清理。")
    if private and s.st_mode & 0o077:
        fail("资料目录的访问权限与独立安装记录不符，暂不清理。")
    return s

def tree_bytes(path, strict=False):
    total = 0
    if not path.exists():
        return total
    device = path.stat().st_dev
    for parent, dirs, files in os.walk(path, followlinks=False):
        for name in dirs + files:
            p = Path(parent) / name
            s = p.lstat()
            if strict:
                if stat.S_ISLNK(s.st_mode) or s.st_dev != device or s.st_uid != os.getuid():
                    fail("资料里发现链接、其他磁盘或其他用户的文件，已停止清理，避免误删。")
                if not (stat.S_ISREG(s.st_mode) or stat.S_ISDIR(s.st_mode)) or stat.S_ISREG(s.st_mode) and s.st_nlink > 1:
                    fail("资料里有无法确认归属的特殊文件，已停止清理。")
            if stat.S_ISREG(s.st_mode):
                total += s.st_size
    return total

def registry_path():
    return HOME / "Library/Application Support/GroupDesk/instances.json"

def read_registry():
    p = registry_path()
    plain_path(p)
    if not p.exists():
        return []
    owned(p, private=True)
    value = json.loads(p.read_text())
    if not isinstance(value, list):
        fail("本机安装记录无法识别，请保留现状。")
    return value

def write_registry(rows):
    p = registry_path()
    plain_path(p)
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    owned(p.parent, directory=True)
    if not rows:
        if p.exists():
            p.unlink()
        return
    fd, tmp = tempfile.mkstemp(prefix=".instances-", dir=p.parent)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(rows, f, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

def register_instance(root, bundle):
    # Called by native init/up. No keys, message contents or database URLs.
    root, bundle = str(Path(root).resolve()), str(Path(bundle).resolve())
    rows = read_registry()
    rows = [r for r in rows if r.get("target") != root]
    rows.append({"target": root, "bundle": bundle})
    write_registry(rows)

def binding(target):
    root = plain_path(target)
    if root in (Path("/"), HOME) or root in HOME.parents or root == BUNDLE or root in BUNDLE.parents:
        fail("这个位置不是可删除的 GroupDesk 独立资料目录。")
    rs = owned(root, directory=True, private=True)
    marker = root / "instance.json"
    owned(marker, private=True)
    meta = json.loads(marker.read_text())
    if meta.get("mode") != "macos-native" or meta.get("format") != 1 or not re.fullmatch(r"gd-[a-z0-9][a-z0-9-]{0,36}", meta.get("project", "")):
        fail("找不到可信的 GroupDesk 本机安装记录，暂不清理。")
    unknown = sorted(p.name for p in root.iterdir() if p.name not in ALLOWED)
    if unknown:
        fail("资料目录里还有未登记的内容：" + "、".join(unknown[:5]) + "。请先把要保留的文件移到别处，再重试。")
    for name in ("config", "data", "run", "logs"):
        owned(root / name, directory=True, private=True)
    def env(name):
        p = root / "config" / name
        owned(p, private=True)
        return dict(line.split("=", 1) for line in p.read_text().splitlines() if line and not line.startswith("#"))
    runtime, appenv = env("runtime.env"), env("app.env")
    url = urlsplit(appenv.get("DATABASE_URL", ""))
    if runtime.get("INSTANCE_ROOT") != str(root) or appenv.get("DATA_DIR") != str(root / "data/files") or url.hostname != "127.0.0.1" or url.path != "/groupdesk" or url.port != int(runtime["PG_PORT"]):
        fail("数据库或资料位置与安装记录不一致，暂不清理。")
    tree_bytes(root, strict=True)
    return root, meta, runtime, (rs.st_dev, rs.st_ino)

def agent_info(root, project):
    p = plain_path(HOME / "Library/LaunchAgents" / ("com.groupdesk." + project + ".plist"))
    if not p.exists():
        return {"path": str(p), "present": False}
    owned(p, private=True)
    value = plistlib.loads(p.read_bytes())
    args = value.get("ProgramArguments", [])
    if value.get("Label") != "com.groupdesk." + project or "--target" not in args or args[args.index("--target")+1] != str(root) or "up" not in args or not any(str(a).endswith("/distribution/manage-macos.py") for a in args):
        fail("同名开机启动项指向了别的安装，暂不清理。")
    return {"path": str(p), "present": True, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}

def app_info(app, root):
    if not app:
        return {"path": None, "removable": False, "bytes": 0, "reason": "本次只处理资料目录，不移除 App。"}
    p = plain_path(app)
    s = owned(p, directory=True)
    if p.suffix != ".app" or p / "Contents/Resources/bundle" != BUNDLE or p == HOME:
        fail("只能卸载当前正在使用的 GroupDesk App，不能选择其他软件。")
    info = plistlib.loads((p / "Contents/Info.plist").read_bytes())
    if info.get("CFBundleIdentifier") != "com.groupdesk.standalone":
        fail("应用身份不匹配，暂不卸载。")
    if str(p).startswith(("/Volumes/", str(HOME / ".Trash") + "/")) or not os.access(p.parent, os.W_OK):
        fail("请先把 GroupDesk 拖到“应用程序”或你自己的文件夹，再从那里打开“卸载与清理”。不要从安装磁盘或废纸篓运行。")
    others = []
    for r in read_registry():
        if r.get("bundle") == str(BUNDLE) and r.get("target") != str(root) and Path(r.get("target", "")).is_dir():
            others.append(r["target"])
    default_base = HOME / "Library/Application Support/GroupDesk"
    if default_base.is_dir():
        for d in default_base.iterdir():
            if d != root and d.is_dir() and not d.is_symlink() and (d / "instance.json").exists():
                others.append(str(d))
    agents = HOME / "Library/LaunchAgents"
    if agents.is_dir():
        for a in agents.glob("com.groupdesk.*.plist"):
            if a.is_symlink():
                continue
            try:
                args = plistlib.loads(a.read_bytes()).get("ProgramArguments", [])
                if any(str(v).startswith(str(BUNDLE) + "/") for v in args) and "--target" in args:
                    target = args[args.index("--target")+1]
                    if target != str(root) and Path(target).exists():
                        others.append(target)
            except (OSError, ValueError, IndexError):
                fail("另一个 GroupDesk 启动项无法核验，暂不移除 App。")
    known = set(validated_pids(root)) if root.exists() else set()
    processes = subprocess.run(["/bin/ps", "-axww", "-o", "pid=", "-o", "command="], text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if processes.returncode:
        fail("暂时无法确认 App 是否被其他安装使用，请稍后重试。")
    for line in processes.stdout.splitlines():
        fields = line.strip().split(None, 1)
        if len(fields) == 2 and fields[0].isdigit() and int(fields[0]) not in known and any(str(BUNDLE / sub) in fields[1] for sub in ("runtime/node/bin/node", "runtime/postgres/bin/postgres", "runtime/python/bin/python3", "integration/macos-robot/entry.py")):
            others.append("另一份仍在运行的 GroupDesk")
    return {"path": str(p), "removable": not others, "bytes": tree_bytes(p),
            "identity": [s.st_dev, s.st_ino],
            "reason": "还有其他安装在使用此 App，App 将保留；只处理本次资料。" if others else "",
            "other_instances": sorted(set(others))}

def preview(target, app=None):
    root = plain_path(target)
    if root.exists():
        root, meta, runtime, identity = binding(root)
        agent = agent_info(root, meta["project"])
        sizes = {name: tree_bytes(root / name) for name in ("data/postgres", "data/files", "config", "logs", "run", "robots", "native-robot-recovery")}
        instance = {"present": True, "identity": list(identity), "project": meta["project"],
                    "marker": digest(meta), "runtime": digest(runtime)}
    else:
        sizes, instance, agent = {}, {"present": False}, None
    appplan = app_info(app, root)
    plan = {"target": str(root), "instance": instance, "agent": agent,
            "app": {k: v for k, v in appplan.items() if k != "bytes"}}
    return {**plan, "plan_hash": digest(plan), "sizes": sizes, "app_bytes": appplan["bytes"],
            "keep": KEEP, "data_bytes": sum(sizes.values()),
            "data_effects": ["本机 GroupDesk 数据库：机器人、群配置、话题、人设、账号和任务记录",
                             "导入到 GroupDesk 的聊天素材、知识库文件和其他上传资料",
                             "保存在此实例的 API Key、密码和连接配置",
                             "此实例的日志和临时运行记录",
                             "本App安装的MaiBot、读取器和桥接的专属配置、密钥与数据（不删除原微信）"]}

def process_command(pid, environment=False):
    args = ["/bin/ps", "eww" if environment else "-ww", "-p", str(pid), "-o", "command="]
    p = subprocess.run(args, text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return p.stdout.strip() if p.returncode == 0 else ""

def live_pid(path):
    if not path.exists():
        return None
    try:
        pid = int(path.read_text().splitlines()[0])
        if pid <= 1:
            fail("运行记录有误，暂不停止服务。")
        os.kill(pid, 0)
        return pid
    except ProcessLookupError:
        return None
    except (ValueError, IndexError):
        fail("运行记录无法识别，暂不停止服务。")

def validated_pids(root):
    found = []
    for svc in SERVICES:
        pid = live_pid(root / "run" / (svc + ".pid"))
        if not pid:
            continue
        cmd = process_command(pid, True)  # captured in memory only; may contain private environment
        scripts = {"app": "server/index.ts", "worker": "server/worker.ts", "interaction-worker": "server/interactions/templates.ts"}
        marker = "DATA_DIR=" + str(root / "data/files")
        if str(BUNDLE / "runtime/node/bin/node") not in cmd or scripts[svc] not in cmd or not re.search(re.escape(marker) + r"(?= [A-Za-z_][A-Za-z0-9_]*=|$)", cmd):
            fail("某个运行记录指向了无法确认归属的程序，已停止卸载，不会强行关闭其他软件。")
        found.append(pid)
    pgfile = root / "data/postgres/postmaster.pid"
    pg = live_pid(pgfile)
    if pg:
        rows = pgfile.read_text().splitlines()
        if len(rows) < 2 or rows[1] != str(root / "data/postgres") or str(BUNDLE / "runtime/postgres/bin/postgres") not in process_command(pg):
            fail("数据库进程不属于这份资料，已停止卸载。")
        found.append(pg)
    if (root / "robots").exists():
        found.extend(management().native_robot_pids(root))
    return found

def management():
    spec = importlib.util.spec_from_file_location("gd_cleanup_manage", BUNDLE / "distribution/manage-macos.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m

def stop_instance(root, meta):
    # Validate every PID before stopping any service.
    validated_pids(root)
    agent = agent_info(root, meta["project"])
    if agent["present"]:
        result = subprocess.run(["/bin/launchctl", "bootout", "gui/" + str(os.getuid()) + "/com.groupdesk." + meta["project"]],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if result.returncode != 0:
            check = subprocess.run(["/bin/launchctl", "print", "gui/" + str(os.getuid()) + "/com.groupdesk." + meta["project"]],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if check.returncode == 0:
                fail("尚未成功关闭自动启动项，请稍后重试；资料没有删除。")
        Path(agent["path"]).unlink()
    m = management()
    if (root / "robots").exists():
        m.stop_native_robots(root)
    i = m.Instance(root)
    for svc in SERVICES:
        i.stop_node_service(svc)
    i.pg_stop()
    if validated_pids(root):
        fail("还有本实例程序没有停止，资料未删除。")

def trash_app(plan):
    if not plan["app"]["removable"]:
        return None
    p = Path(plan["app"]["path"])
    fresh = app_info(p, Path(plan["target"]))
    if fresh["identity"] != plan["app"]["identity"] or not fresh["removable"]:
        fail("App 已经变化或正被其他实例使用，请重新查看清理清单。")
    trash = plain_path(HOME / ".Trash")
    trash.mkdir(mode=0o700, exist_ok=True)
    owned(trash, directory=True)
    dest = trash / ("GroupDesk-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3) + ".app")
    os.rename(p, dest)
    return str(dest)

def _execute(target, app, mode, expected_hash, confirmation):
    if mode not in ("keep", "delete") or confirmation != ("删除本机资料" if mode == "delete" else "保留资料卸载"):
        fail("请先选择卸载方式，并完成确认。")
    p = preview(target, app)
    if p["plan_hash"] != expected_hash:
        fail("安装位置或清理范围发生了变化，请重新打开清单再确认；尚未删除资料。")
    root = Path(p["target"])
    result = {"status": "completed", "mode": mode, "data_deleted": False,
              "data_retained": bool(p["instance"]["present"]), "app_trashed": False,
              "app_retained_reason": p["app"]["reason"], "target": str(root), "keep": KEEP}
    if p["instance"]["present"]:
        _, meta, _, identity = binding(root)
        stop_instance(root, meta)
        # Recheck all path protections after shutdown; no broad parent-directory deletion.
        _, _, _, current = binding(root)
        if list(current) != p["instance"]["identity"]:
            fail("资料目录发生变化，已停止清理。")
        if mode == "delete":
            shutil.rmtree(root)
            result.update(data_deleted=True, data_retained=False)
            rows = [r for r in read_registry() if r.get("target") != str(root)]
            write_registry(rows)
    try:
        destination = trash_app(p)
        result["app_trashed"] = bool(destination)
    except (OSError, CleanupError):
        result["status"] = "partial"
        result["app_retained_reason"] = "资料处理已完成，但 App 没有移入废纸篓。请关闭 App 后，在访达中手动把它移入废纸篓。"
    return result


def execute(target, app, mode, expected_hash, confirmation):
    import contextlib
    import fcntl
    p = preview(target, app)
    locks = []
    if p["instance"]["present"]:
        locks.append(Path(p["target"]) / "instance.json")
    if app:
        locks.append(Path(p["app"]["path"]) / "Contents/Info.plist")
    with contextlib.ExitStack() as stack:
        for path in locks:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            stack.callback(os.close, fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                fail("另一项卸载正在处理，请等它完成后再试。")
        return _execute(target, app, mode, expected_hash, confirmation)


def size_text(n):
    if n < 1024 * 1024:
        return str(round(n / 1024, 1)) + " KB"
    return str(round(n / (1024 * 1024), 1)) + " MB"

def osa(script, args=()):
    p = subprocess.run(["/usr/bin/osascript", "-", *map(str, args)], input=script, text=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode:
        if "-128" in p.stderr or "-1711" in p.stderr:
            return None
        fail("系统窗口未能打开。此次操作没有继续；请重新打开 App。")
    return p.stdout.strip()

def dialog(title, text, buttons=("返回", "继续"), destructive=False):
    script = """on run argv
set labels to {}
repeat with n from 4 to (count argv)
set end of labels to item n of argv
end repeat
return button returned of (display dialog (item 2 of argv) with title (item 1 of argv) buttons labels default button 1 cancel button 1 with icon caution)
end run"""
    return osa(script, [title, text, str(destructive), *buttons])

def choose(title, prompt, labels):
    return osa("""on run argv
set choices to items 3 thru -1 of argv
set answer to choose from list choices with title (item 1 of argv) with prompt (item 2 of argv) OK button name "查看清单" cancel button name "返回" default items {item 1 of choices}
if answer is false then return ""
return item 1 of answer
end run""", [title, prompt, *labels])

def backup_gui(target):
    m = management()
    m.gpg_tools()
    dest = osa("""on run
set p to choose file name with prompt "把备份另存到哪里？请选资料目录以外的位置。" default name "GroupDesk-备份.gpg"
return POSIX path of p
end run""")
    if not dest:
        return
    target = plain_path(target)
    output = plain_path(dest)
    if output == target or target in output.parents:
        fail("请把备份保存在资料文件夹以外，否则彻底清理时会一并删除。")
    password = osa("""on run
set backupPassword to text returned of (display dialog "请设置至少 16 位的备份密码，并自己妥善保存。忘记密码就无法恢复。" with title "设置备份密码" default answer "" with hidden answer buttons {"取消", "继续"} default button 2 cancel button 1)
set repeatedPassword to text returned of (display dialog "请再输入一次备份密码。" with title "确认备份密码" default answer "" with hidden answer buttons {"取消", "继续"} default button 2 cancel button 1)
if backupPassword is not repeatedPassword then error "两次密码不一致"
return backupPassword
end run""")
    if not password:
        return
    if len(password) < 16:
        fail("备份密码需要至少 16 位。资料尚未删除。")
    m = management()
    import argparse
    with tempfile.TemporaryDirectory(prefix="gd-backup-password-") as tmp:
        key = Path(tmp) / "password"
        key.write_text(password)
        key.chmod(0o600)
        password = None
        m.backup(argparse.Namespace(target=str(target), output=str(output), passphrase_file=str(key),
                                    node_bin=None, postgres_bin=None))
    dialog("备份已保存", "备份文件：\n" + str(output) + "\n\n请妥善保存备份密码。返回后可继续卸载。", ("返回",))

def preview_text(p, mode):
    if mode == "keep":
        text = "会做：\n• 关闭当前 GroupDesk 和它自带的数据库\n• 取消这份安装的登录自启\n• 把 App 移到废纸篓\n\n会保留：\n• 数据库、聊天素材、账号、Key 配置和日志\n• 重新安装后，可以继续使用这些资料"
    else:
        text = "将永久删除这份安装的：\n" + "\n".join("• " + x for x in p["data_effects"]) + "\n\n还会关闭服务、取消这份安装的自启，并把 App 移到废纸篓。\n\n这些资料无法从 App 撤销；以后重新安装会是一个空站点。"
    if not p["instance"]["present"]:
        text += "\n\n没有发现此位置的 GroupDesk 资料，本次只处理 App。"
    text += "\n\n资料位置：\n" + p["target"]
    text += "\n资料约 " + size_text(p["data_bytes"]) + "；App 约 " + size_text(p["app_bytes"])
    text += "\nApp 移入废纸篓后，清空废纸篓才会释放它占用的空间。"
    if p["app"]["reason"]:
        text += "\n\n注意：" + p["app"]["reason"]
    return text

def gui(target, app):
    labels = ["保留我的资料，只卸载 App", "删除本机资料，并卸载 App"]
    while True:
        selected = choose("GroupDesk · 卸载与清理", "请选择一种方式。先查看清单，再确认；现在还不会删除。", labels)
        if selected not in labels:
            return
        mode = "keep" if selected == labels[0] else "delete"
        p = preview(target, app)
        buttons = ("返回", "先备份", "继续") if p["instance"]["present"] else ("返回", "继续")
        choice = dialog("请看清本次处理范围", preview_text(p, mode), buttons)
        if choice == "先备份":
            validated_pids(Path(target))
            backup_gui(target)
            continue
        if choice != "继续":
            continue
        text = "以下内容不会删除：\n" + "\n".join("• " + x for x in KEEP)
        text += "\n\n本次只处理上一步显示的安装位置。"
        if dialog("这些内容会保留", text, ("返回", "我明白了")) != "我明白了":
            continue
        word = "删除本机资料" if mode == "delete" else "保留资料卸载"
        if mode == "delete":
            typed = osa("""on run argv
return text returned of (display dialog "最后确认：此实例数据库、素材和 Key 配置将永久删除。\n\n请输入：删除本机资料" with title "确认永久删除" default answer "" buttons {"取消", "确认删除"} default button 1 cancel button 1 with icon caution)
end run""")
            if typed != word:
                if typed:
                    dialog("没有删除", "输入的文字不一致，资料保持不变。", ("返回",))
                continue
        else:
            if dialog("确认卸载", "会停止服务并卸载 App，你的资料保留在原位置。", ("返回", "确认卸载")) != "确认卸载":
                continue
        osa('display notification "正在停止服务并按清单处理，请稍候；完成后会显示结果。" with title "GroupDesk"')
        result = execute(target, app, mode, p["plan_hash"], word)
        if result["data_deleted"]:
            text = "这份安装的数据库、素材、配置和日志已删除。"
        elif result["data_retained"]:
            text = "你的资料已保留在：\n" + result["target"] + "\n重新安装后可以继续使用。"
        else:
            text = "此位置没有本机资料需要删除。"
        text += "\n\n" + ("App 已移入废纸篓；清空废纸篓后才释放 App 的空间。" if result["app_trashed"] else result["app_retained_reason"])
        text += "\n\n微信、其他软件、其他实例和另存的备份保持不变。"
        dialog("处理完成" if result["status"] == "completed" else "部分完成，请看说明", text, ("关闭",))
        return

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["gui", "preview", "uninstall"])
    p.add_argument("--target", required=True)
    p.add_argument("--app")
    p.add_argument("--mode", choices=["keep", "delete"])
    p.add_argument("--plan-hash")
    p.add_argument("--confirm")
    a = p.parse_args()
    if a.action == "preview":
        print(json.dumps(preview(a.target, a.app), ensure_ascii=False, indent=2))
    elif a.action == "uninstall":
        print(json.dumps(execute(a.target, a.app, a.mode, a.plan_hash, a.confirm), ensure_ascii=False, indent=2))
    else:
        gui(a.target, a.app)

if __name__ == "__main__":
    try:
        main()
    except (CleanupError, OSError, ValueError, KeyError, subprocess.CalledProcessError, RuntimeError) as e:
        if "gui" in sys.argv[1:2]:
            dialog("操作没有全部完成", str(e) if isinstance(e, CleanupError) else
                   "没有强行继续。请保留当前文件和备份，重新打开“卸载与清理”查看；不要手动删除不认识的目录。", ("关闭",))
        else:
            print("GroupDesk cleanup stopped: " + (str(e) if isinstance(e, CleanupError) else "请核对本机安装记录；未扩大清理范围。"), file=sys.stderr)
        sys.exit(1)

