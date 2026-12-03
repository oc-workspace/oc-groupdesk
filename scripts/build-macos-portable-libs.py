#!/usr/bin/env python3
"""Rebuild PostgreSQL's exact OpenSSL/Zstd dependencies for the declared macOS target."""
import argparse,hashlib,json,os,shutil,subprocess,sys,tarfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def main():
 p=argparse.ArgumentParser();p.add_argument("--sources",required=True);p.add_argument("--work",required=True);p.add_argument("--output",required=True);p.add_argument("--lock",default=str(ROOT/"distribution/macos-runtime-lock.json"));a=p.parse_args()
 lock=json.loads(Path(a.lock).read_text());work=Path(a.work).resolve();out=Path(a.output).resolve();sources=Path(a.sources).resolve()
 if sys.platform!="darwin" or work.exists() or out.exists():raise RuntimeError("Use macOS and new private build directories")
 work.mkdir(parents=True);(out/"lib").mkdir(parents=True);(out/"licenses").mkdir()
 env=os.environ.copy();env.update(PATH="/usr/bin:/bin:/usr/sbin:/sbin",MACOSX_DEPLOYMENT_TARGET=lock["minimum_macos"],CFLAGS="-O2 -mmacosx-version-min="+lock["minimum_macos"],LDFLAGS="-mmacosx-version-min="+lock["minimum_macos"])
 records=[]
 for item in lock["postgres_portable_dependencies"]:
  archive=sources/item["file"]
  if sha(archive)!=item["sha256"]:raise RuntimeError("Source checksum mismatch")
  unpack=work/item["name"];unpack.mkdir()
  with tarfile.open(archive) as tar:tar.extractall(unpack,filter="data")
  src=next(unpack.iterdir());prefix=work/(item["name"]+"-prefix")
  if item["name"]=="openssl":
   commands=[["/usr/bin/perl","Configure","darwin64-arm64-cc","shared","no-tests","--prefix="+str(prefix),"--libdir=lib","-mmacosx-version-min="+lock["minimum_macos"]],["/usr/bin/make","-j4","build_libs"],["/usr/bin/make","install_dev"]]
   binaries={"libssl.3.dylib":prefix/"lib/libssl.3.dylib","libcrypto.3.dylib":prefix/"lib/libcrypto.3.dylib"}
  else:
   commands=[["/usr/bin/make","-C","lib","-j4"],["/usr/bin/make","-C","lib","install","PREFIX="+str(prefix)]]
   binaries={"libzstd.1.dylib":prefix/"lib/libzstd.1.dylib"}
  with (work/(item["name"]+".log")).open("w") as log:
   for command in commands:subprocess.run(command,cwd=src,env=env,stdout=log,stderr=subprocess.STDOUT,check=True)
  for name,path in binaries.items():shutil.copy2(path.resolve(),out/"lib"/name)
  for name in ("LICENSE","LICENSE.txt","NOTICE","NOTICE.txt","COPYING"):
   path=src/name
   if path.is_file():shutil.copy2(path,out/"licenses"/(item["name"]+"-"+name))
  records.append(item);print("Built portable "+item["name"]+" "+item["version"],flush=True)
 files={str(p.relative_to(out)):sha(p) for p in out.rglob("*") if p.is_file()}
 (out/"BUILD-MANIFEST.json").write_text(json.dumps({"format":1,"minimum_macos":lock["minimum_macos"],"source":records,"files":files},indent=2)+"\n")
if __name__=="__main__":main()

