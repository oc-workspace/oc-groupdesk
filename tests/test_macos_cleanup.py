import importlib.util,json,os,plistlib,tempfile,unittest
from pathlib import Path
from unittest.mock import patch,Mock

spec=importlib.util.spec_from_file_location("gdcleanup",Path(__file__).resolve().parents[1]/"distribution/macos-cleanup.py")
c=importlib.util.module_from_spec(spec);spec.loader.exec_module(c)

class CleanupTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
  self.base=Path(self.tmp.name).resolve();self.home=self.base/"home";self.home.mkdir(mode=0o700)
  self.app=self.base/"GroupDesk.app";self.bundle=self.app/"Contents/Resources/bundle"
  (self.bundle/"distribution").mkdir(parents=True)
  (self.app/"Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier":"com.groupdesk.standalone"}))
  self.patches=[patch.object(c,"HOME",self.home),patch.object(c,"BUNDLE",self.bundle)]
  for p in self.patches:p.start();self.addCleanup(p.stop)
  self.root=self.make_instance(self.home/"Library/Application Support/GroupDesk/default")
 def make_instance(self,p):
  p.mkdir(parents=True,mode=0o700)
  for name in ["config","data","run","logs","data/postgres","data/files"]:(p/name).mkdir(mode=0o700,exist_ok=True)
  (p/"instance.json").write_text(json.dumps({"format":1,"mode":"macos-native","project":"gd-test"}))
  (p/"instance.json").chmod(0o600)
  (p/"config/runtime.env").write_text("INSTANCE_ROOT="+str(p)+"\nPG_PORT=55531\n")
  (p/"config/app.env").write_text("DATA_DIR="+str(p/"data/files")+"\nDATABASE_URL=postgres://synthetic@127.0.0.1:55531/groupdesk\n")
  for f in (p/"config").iterdir():f.chmod(0o600)
  (p/"data/files/keep.txt").write_text("synthetic user material")
  return p
 def execute(self,mode,app=True):
  p=c.preview(self.root,self.app if app else None)
  return c.execute(self.root,self.app if app else None,mode,p["plan_hash"],"删除本机资料" if mode=="delete" else "保留资料卸载")
 def test_keep_data_and_trash_only_current_app(self):
  other=self.base/"unrelated";other.write_text("keep")
  with patch.object(c,"stop_instance") as stop:r=self.execute("keep")
  self.assertTrue(r["app_trashed"]);self.assertTrue(r["data_retained"])
  self.assertTrue((self.root/"data/files/keep.txt").exists());self.assertEqual(other.read_text(),"keep");stop.assert_called_once()
 def test_delete_only_owned_instance_preserves_backup_and_other_instance(self):
  backup=self.home/"backup.gpg";backup.write_text("keep")
  other=self.make_instance(self.base/"other")
  c.register_instance(self.root,self.bundle)
  with patch.object(c,"stop_instance"):r=self.execute("delete")
  self.assertFalse(self.root.exists());self.assertTrue(backup.exists());self.assertTrue(other.exists());self.assertTrue(r["data_deleted"])
 def test_shared_app_is_retained_while_current_instance_is_cleaned(self):
  other=self.make_instance(self.base/"other")
  c.register_instance(other,self.bundle)
  with patch.object(c,"stop_instance"):r=self.execute("delete")
  self.assertTrue(self.app.exists());self.assertTrue(other.exists());self.assertFalse(r["app_trashed"]);self.assertIn("其他安装",r["app_retained_reason"])
 def test_unknown_content_rejects_cleanup(self):
  (self.root/"backups").mkdir()
  self.assertRaises(c.CleanupError,c.preview,self.root,self.app)
  self.assertTrue((self.root/"data/files/keep.txt").exists())
 def test_symlink_target_and_inner_link_are_rejected(self):
  alias=self.base/"alias";alias.symlink_to(self.root)
  self.assertRaises(c.CleanupError,c.preview,alias,self.app)
  (self.root/"data/files/external").symlink_to(self.home)
  self.assertRaises(c.CleanupError,c.preview,self.root,self.app)
 def test_shared_hardlink_is_rejected(self):
  external=self.base/"outside";external.write_text("keep")
  os.link(external,self.root/"data/files/shared")
  self.assertRaises(c.CleanupError,c.preview,self.root,self.app)
 def test_foreign_database_configuration_is_rejected(self):
  p=self.root/"config/app.env";p.write_text(p.read_text().replace("127.0.0.1","other.example"))
  self.assertRaises(c.CleanupError,c.preview,self.root,self.app)
 def test_scope_change_or_wrong_confirmation_never_stops_or_deletes(self):
  plan=c.preview(self.root,self.app)
  (self.root/"instance.json").write_text(json.dumps({"format":1,"mode":"macos-native","project":"gd-changed"}))
  with patch.object(c,"stop_instance") as stop:
   self.assertRaises(c.CleanupError,c.execute,self.root,self.app,"delete",plan["plan_hash"],"删除本机资料")
   stop.assert_not_called()
  self.assertTrue(self.root.exists())
 def test_wrong_confirmation_keeps_everything(self):
  p=c.preview(self.root,self.app)
  with patch.object(c,"stop_instance") as stop:
   self.assertRaises(c.CleanupError,c.execute,self.root,self.app,"delete",p["plan_hash"],"yes")
   stop.assert_not_called()
 def test_wrong_pid_is_never_signalled(self):
  (self.root/"run/app.pid").write_text(str(os.getpid()))
  with patch.object(c,"process_command",return_value="unrelated program"):
   self.assertRaises(c.CleanupError,c.validated_pids,self.root)
 def test_wrong_launchagent_is_retained(self):
  p=self.home/"Library/LaunchAgents/com.groupdesk.gd-test.plist";p.parent.mkdir(parents=True)
  p.write_bytes(plistlib.dumps({"Label":"com.groupdesk.gd-test","ProgramArguments":["python","/other/distribution/manage-macos.py","up","--target","/other"]}));p.chmod(0o600)
  self.assertRaises(c.CleanupError,c.preview,self.root,self.app);self.assertTrue(p.exists())
 def test_app_identity_or_running_from_trash_blocks_removal(self):
  (self.app/"Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier":"another.app"}))
  self.assertRaises(c.CleanupError,c.preview,self.root,self.app)
 def test_move_failure_reports_partial_after_data_cleanup(self):
  with patch.object(c,"stop_instance"),patch.object(c,"trash_app",side_effect=OSError("synthetic")):
   r=self.execute("delete")
  self.assertEqual(r["status"],"partial");self.assertTrue(r["data_deleted"]);self.assertTrue(self.app.exists())
 def test_gui_cancel_does_not_stop_or_delete(self):
  with patch.object(c,"choose",return_value=None),patch.object(c,"execute") as execute:
   c.gui(str(self.root),str(self.app));execute.assert_not_called()
 def test_gui_wrong_final_text_does_not_delete(self):
  with patch.object(c,"choose",side_effect=["删除本机资料，并卸载 App",None]),patch.object(c,"dialog",side_effect=["继续","我明白了","返回"]),patch.object(c,"osa",return_value="wrong"),patch.object(c,"execute") as execute:
   c.gui(str(self.root),str(self.app));execute.assert_not_called()
 def test_live_log_writes_do_not_invalidate_scope_preview(self):
  first=c.preview(self.root,self.app)
  (self.root/"logs/app.log").write_text("new log line")
  self.assertEqual(first["plan_hash"],c.preview(self.root,self.app)["plan_hash"])
 def test_new_other_instance_invalidates_app_removal_preview(self):
  first=c.preview(self.root,self.app);other=self.make_instance(self.base/"other");c.register_instance(other,self.bundle)
  self.assertNotEqual(first["plan_hash"],c.preview(self.root,self.app)["plan_hash"])
 def test_no_instance_only_trashes_verified_app(self):
  import shutil
  shutil.rmtree(self.root)
  missing=self.base/"never-installed";p=c.preview(missing,self.app)
  with patch.object(c,"stop_instance") as stop:
   r=c.execute(missing,self.app,"delete",p["plan_hash"],"删除本机资料");stop.assert_not_called()
  self.assertTrue(r["app_trashed"]);self.assertFalse(r["data_deleted"])

if __name__=="__main__":unittest.main()

