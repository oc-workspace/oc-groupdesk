import hashlib,importlib.util,io,json,os,tarfile,tempfile,unittest
from pathlib import Path
from unittest.mock import Mock,patch
ROOT=Path(__file__).resolve().parents[1]
def load(name,path):
 spec=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m
m=load("offline_manage",ROOT/"distribution/manage-macos.py")
pkg=load("offline_pkg",ROOT/"scripts/package-macos-native.py")
class OfflineSafety(unittest.TestCase):
 def test_python_archive_checksum_is_required_before_extract(self):
  with tempfile.TemporaryDirectory() as tmp:
   p=Path(tmp);archive=p/"runtime.tar.gz";archive.write_bytes(b"changed")
   self.assertRaises(RuntimeError,pkg.bundle_python,archive,"bad-digest",p/"out");self.assertFalse((p/"out").exists())
 def test_python_archive_cannot_write_outside_staging(self):
  with tempfile.TemporaryDirectory() as tmp:
   p=Path(tmp);archive=p/"runtime.tar.gz"
   with tarfile.open(archive,"w:gz") as t:
    member=tarfile.TarInfo("../../outside");member.size=1;t.addfile(member,io.BytesIO(b"x"))
   self.assertRaises(tarfile.TarError,pkg.bundle_python,archive,hashlib.sha256(archive.read_bytes()).hexdigest(),p/"out")
 def test_launcher_requires_only_the_bundled_python(self):
  self.assertIn('PY="$BUNDLE_DIR/runtime/python/bin/python3"',pkg.LAUNCHER_SCRIPT)
  self.assertNotIn("find_python3",pkg.LAUNCHER_SCRIPT);self.assertNotIn("brew install",pkg.LAUNCHER_SCRIPT)
  self.assertIn('-I -B "$SETUP"',pkg.LAUNCHER_SCRIPT)
 def test_gpg_prefers_bundle_and_does_not_consult_user_installation(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);folder=root/"runtime/gnupg/bin";folder.mkdir(parents=True)
   for name in ("gpg","gpg-agent","gpgconf"):(folder/name).touch()
   with patch.object(m,"BUNDLE",root),patch.object(m.shutil,"which") as which:
    self.assertEqual(m.gpg_tools()[0],folder/"gpg");which.assert_not_called()
 def test_complete_package_with_missing_gpg_never_falls_back_to_global_keys(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);(root/"RUNTIME-MANIFEST.json").write_text(json.dumps({"offline_self_contained":True}))
   with patch.object(m,"BUNDLE",root),patch.object(m.shutil,"which") as which:
    self.assertRaises(RuntimeError,m.gpg_tools);which.assert_not_called()
 def test_passphrase_permissions_and_symlinks_are_checked_before_agent_start(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);key=root/"key";key.write_text("synthetic-private-password");key.chmod(0o644);alias=root/"alias";alias.symlink_to(key)
   with patch.object(m,"gpg_tools",return_value=(root/"gpg",root/"agent",root/"conf")),patch.object(m.subprocess,"Popen") as popen:
    for path in (key,alias):
     with self.assertRaises(RuntimeError):
      with m.gpg([],path):pass
    popen.assert_not_called()
 def test_temporary_agent_is_stopped_even_if_encrypt_fails(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);key=root/"key";key.write_text("synthetic-private-password");key.chmod(0o600);sock=root/"socket";sock.touch()
   agent=Mock();agent.poll.return_value=None
   with patch.object(m,"gpg_tools",return_value=(root/"gpg",root/"agent",root/"conf")),patch.object(m.subprocess,"check_output",return_value=str(sock)),patch.object(m.subprocess,"Popen",return_value=agent) as popen:
    with self.assertRaisesRegex(RuntimeError,"synthetic failure"):
     with m.gpg(["--symmetric"],key) as command:
      self.assertIn("--no-autostart",command);self.assertNotIn("synthetic-private-password"," ".join(command));raise RuntimeError("synthetic failure")
    agent.terminate.assert_called_once();agent.wait.assert_called_once()
    private_home=popen.call_args.kwargs["env"]["GNUPGHOME"];self.assertNotEqual(private_home,str(Path.home()/".gnupg"));self.assertFalse(Path(private_home).exists())
 def test_runtime_minimum_os_is_not_silently_understated(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);(root/"runtime").mkdir();(root/"runtime/binary").touch()
   with patch.object(pkg,"is_macho",return_value=True),patch.object(pkg,"capture",return_value="cmd LC_BUILD_VERSION\nminos 15.0\n"):
    self.assertRaises(RuntimeError,pkg.verify_runtime_minimum,root,"14.0")
if __name__=="__main__":unittest.main()

