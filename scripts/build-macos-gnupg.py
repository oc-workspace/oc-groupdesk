#!/usr/bin/env python3
"""Build a private macOS GnuPG runtime from pinned upstream sources. No brew/global install."""
import argparse,hashlib,json,os,shutil,subprocess,sys,tarfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
def main():
 p=argparse.ArgumentParser()
 p.add_argument("--sources",required=True);p.add_argument("--work",required=True);p.add_argument("--output",required=True)
 p.add_argument("--lock",default=str(ROOT/"distribution/macos-runtime-lock.json"))
 a=p.parse_args();lock=json.loads(Path(a.lock).read_text());sources=Path(a.sources).resolve();work=Path(a.work).resolve();out=Path(a.output).resolve()
 if sys.platform!="darwin" or out.exists() or work.exists():raise RuntimeError("Use macOS and NEW output/work directories")
 work.mkdir(parents=True);prefix=work/"prefix";prefix.mkdir();out.mkdir(parents=True)
 env=os.environ.copy();env.update(PATH=str(prefix/"bin")+":/usr/bin:/bin:/usr/sbin:/sbin",MACOSX_DEPLOYMENT_TARGET=lock["minimum_macos"],CFLAGS="-O2 -mmacosx-version-min="+lock["minimum_macos"],LDFLAGS="-L"+str(prefix/"lib")+" -mmacosx-version-min="+lock["minimum_macos"],PKG_CONFIG_LIBDIR=str(prefix/"lib/pkgconfig"),PKG_CONFIG_PATH=str(prefix/"lib/pkgconfig"))
 settings=[]
 for item in lock["gnupg"]:
  archive=sources/item["file"]
  if hashlib.sha256(archive.read_bytes()).hexdigest()!=item["sha256"]:raise RuntimeError("Upstream source checksum mismatch")
  dest=work/(item["name"]+"-source");dest.mkdir()
  with tarfile.open(archive) as tar:tar.extractall(dest,filter="data")
  roots=list(dest.iterdir())
  if len(roots)!=1 or not roots[0].is_dir():raise RuntimeError("Unexpected source root")
  src=roots[0];args=["./configure","--prefix="+str(prefix),"--disable-nls"]
  if item["name"]!="gnupg":
   args+=["--disable-shared","--enable-static","--with-libgpg-error-prefix="+str(prefix)]
  else:
   args+=["--disable-gpgsm","--disable-scdaemon","--disable-dirmngr","--disable-g13","--disable-wks-tools","--disable-doc","--disable-sqlite","--disable-ldap","--disable-ccid-driver","--without-readline"]
   args+=["--with-"+name+"-prefix="+str(prefix) for name in ("libgpg-error","libgcrypt","libassuan","libksba","npth")]
  if item["name"]=="libgcrypt":
   # Portable C path avoids unsupported assembler CFI on older macOS deployment targets.
   args.append("--disable-asm")
  settings.append({"component":item["name"],"configure":args})
  with (work/(item["name"]+".log")).open("w") as log:
   for command in (args,["/usr/bin/make","-j4"],["/usr/bin/make","install"]):
    subprocess.run(command,cwd=src,env=env,stdout=log,stderr=subprocess.STDOUT,check=True)
  print("Built "+item["name"]+" "+item["version"],flush=True)
 (out/"bin").mkdir()
 for name in ("gpg","gpg-agent","gpgconf"):
  target=out/"bin"/name;shutil.copy2(prefix/"bin"/name,target);target.chmod(0o755)
  lines=subprocess.check_output(["/usr/bin/otool","-L",str(target)],text=True).splitlines()[1:]
  for line in lines:
   dependency=line.strip().split(" (",1)[0]
   if dependency and not dependency.startswith(("/usr/lib/","/System/Library/")):raise RuntimeError("Non-system GnuPG dependency: "+dependency)
  subprocess.run(["/usr/bin/codesign","--force","--sign","-",str(target)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
 sourceout=out/"corresponding-source";sourceout.mkdir()
 for item in lock["gnupg"]:shutil.copy2(sources/item["file"],sourceout/item["file"])
 shutil.copy2(Path(__file__),sourceout/"build-macos-gnupg.py");shutil.copy2(a.lock,sourceout/"macos-runtime-lock.json")
 (sourceout/"BUILD.json").write_text(json.dumps({"format":1,"settings":settings,"deployment_target":lock["minimum_macos"],"static_dependency_libraries":True},indent=2))
 (out/"LICENSE-NOTICE.txt").write_text("GnuPG is GPL-3.0-or-later. Library licenses and complete corresponding sources are included in corresponding-source/*.tar.bz2. Build recipe, pinned checksums and configure options are included for reproduction. This is a separate command-line program, not linked into GroupDesk.\n")
 report={"format":1,"version":next(i["version"] for i in lock["gnupg"] if i["name"]=="gnupg"),"platform":lock["platform"],"source_verified":True,"only_system_dynamic_dependencies":True,"corresponding_source_included":True}
 (out/"BUILD-MANIFEST.json").write_text(json.dumps(report,indent=2)+"\n");print(json.dumps(report),flush=True)
if __name__=="__main__":main()

