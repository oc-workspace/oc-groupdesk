import argparse,importlib.util,json,os,tempfile,unittest
from pathlib import Path
from unittest.mock import Mock,patch
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("gd_setup_tests",ROOT/"distribution/macos-setup.py")
s=importlib.util.module_from_spec(spec);spec.loader.exec_module(s)

class SetupTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.base=Path(self.tmp.name).resolve()
  self.home=self.base/"user";self.home.mkdir(mode=0o700);self.target=self.base/"site"
  self.pw=self.base/"pw";self.pw.write_text("synthetic-admin-password-2026");self.pw.chmod(0o600)
  self.patchers=[patch.object(s.c,"HOME",self.home),patch.object(s.m,"find_node",return_value=(Path("/bin/true"),"v24.22.3")),patch.object(s.m,"find_postgres",return_value={"bin":Path("/bin")}),patch.object(s.m,"register_native_instance"),patch.object(s.m,"port_available",return_value=True),patch.object(s.m,"pick_pg_port",return_value=55993)]
  for p in self.patchers:p.start();self.addCleanup(p.stop)
 def initialize(self):
  s.m.initialize(argparse.Namespace(target=str(self.target),node_bin=None,postgres_bin=None,admin="admin",admin_password_file=str(self.pw),project="gd-test",port=3110,pg_port=0,origin=None,isolated=True))
  return self.target
 def mark_database(self,installed=None):
  p=self.target/"data/postgres/PG_VERSION";p.write_text("16")
  if installed is not None:s.m.json_write(self.target/"installation.json",{"format":1,"target":str(self.target),"phase":"ready","installed_version":installed})
 def plan(self):return s.inspect(self.target)
 def perform(self,**kwargs):
  return s.perform(self.target,self.plan()["plan_hash"],self.pw,**kwargs)
 def fake_runtime(self,worker=False):
  i=Mock();i.service_pid.side_effect=lambda svc:123 if worker and svc=="worker" else None
  i.pg_running.return_value=True
  i.sql.side_effect=lambda db,query:"0" if "datname<>" in query else "f" if "to_regclass" in query else "1"
  return i
 def test_new_inspection_does_not_create_directories(self):
  self.assertEqual(self.plan()["state"],"new");self.assertFalse(self.target.exists())
 def test_fresh_initialization_commits_complete_config_and_journal_atomically(self):
  self.initialize();self.assertEqual(self.plan()["state"],"continue")
  self.assertEqual(list(self.base.glob(".site.install-*")),[])
  self.assertEqual(json.loads((self.target/"setup-intent.json").read_text())["phase"],"prepared")
 def test_prepared_stage_resumes_without_resetting_password_or_keys(self):
  self.initialize();before=(self.target/"config/app.env").read_bytes();stage=self.base/".site.install-resume";os.rename(self.target,stage)
  self.assertEqual(self.plan()["state"],"staged")
  with patch.object(s,"start"):self.perform()
  self.assertEqual((self.target/"config/app.env").read_bytes(),before)
 def test_unfinished_stage_is_preserved_then_new_setup_is_created(self):
  stage=self.base/".site.install-resume";stage.mkdir(mode=0o700)
  s.m.json_write(stage/"setup-intent.json",{"format":1,"mode":"macos-native-setup","target":str(self.target),"phase":"preparing"})
  (stage/"incomplete-config").write_text("synthetic")
  with patch.object(s,"start"):self.perform()
  preserved=list((self.base/"GroupDesk 安装恢复副本").glob("未完成准备-*"))
  self.assertEqual((preserved[0]/"incomplete-config").read_text(),"synthetic");self.assertTrue((self.target/"instance.json").exists())
 def test_stage_with_data_is_never_treated_as_empty_rubbish(self):
  self.initialize();stage=self.base/".site.install-resume";os.rename(self.target,stage);(stage/"data/files/material").write_text("keep")
  self.assertRaises(s.c.CleanupError,self.plan)
 def test_multiple_stages_are_not_silently_selected(self):
  self.initialize();stage=self.base/".site.install-one";os.rename(self.target,stage)
  import shutil;shutil.copytree(stage,self.base/".site.install-two")
  self.assertRaises(s.c.CleanupError,self.plan)
 def test_modified_prepared_stage_is_rejected(self):
  self.initialize();stage=self.base/".site.install-resume";os.rename(self.target,stage)
  with (stage/"config/app.env").open("a") as f:f.write("EXTRA=changed\n")
  self.assertRaises(s.c.CleanupError,self.plan)
 def test_empty_partial_install_can_continue(self):
  (self.target/"config").mkdir(parents=True,mode=0o700);self.target.chmod(0o700)
  self.assertEqual(self.plan()["state"],"empty")
  with patch.object(s,"start"):self.perform()
  self.assertTrue((self.target/"instance.json").exists())
 def test_unknown_partial_files_are_kept_and_install_stops(self):
  self.target.mkdir(mode=0o700);(self.target/"my-file").write_text("keep")
  self.assertRaises(s.c.CleanupError,self.plan);self.assertEqual((self.target/"my-file").read_text(),"keep")
 def test_missing_marker_is_rebuilt_from_matching_configuration_without_key_reset(self):
  self.initialize();data=(self.target/"config/app.env").read_bytes();(self.target/"instance.json").unlink()
  self.assertEqual(self.plan()["state"],"repair")
  with patch.object(s,"start"):self.perform()
  self.assertEqual((self.target/"config/app.env").read_bytes(),data);self.assertTrue((self.target/"instance.json").exists())
 def test_missing_run_directory_is_repaired(self):
  self.initialize();(self.target/"run").rmdir()
  with patch.object(s,"start"):self.perform()
  self.assertTrue((self.target/"run").is_dir())
 def test_missing_key_is_not_replaced_with_a_new_one(self):
  self.initialize();p=self.target/"config/app.env";p.write_text("\n".join(x for x in p.read_text().splitlines() if not x.startswith("MODEL_ENCRYPTION_KEY="))+"\n")
  self.assertRaises(s.c.CleanupError,self.plan)
 def test_material_or_previous_ready_state_without_database_is_not_reset(self):
  self.initialize();(self.target/"data/files/material").write_text("keep")
  self.assertRaises(s.c.CleanupError,self.plan)
 def test_unrecognised_database_files_are_not_deleted(self):
  self.initialize();(self.target/"data/postgres/previous-db").write_text("keep")
  self.assertRaises(s.c.CleanupError,self.plan)
 def test_different_postgres_major_is_blocked(self):
  self.initialize();(self.target/"data/postgres/PG_VERSION").write_text("15")
  self.assertRaises(s.c.CleanupError,self.plan)
 def test_known_newer_installation_cannot_be_downgraded(self):
  self.initialize();self.mark_database("0.1.0-standalone-20991231-r99")
  with patch.object(s,"version",return_value="0.1.0-standalone-20261203-r3"):self.assertRaises(s.c.CleanupError,self.plan)
 def test_scope_change_prevents_any_start_or_reset(self):
  self.initialize();p=self.plan();(self.target/"config/app.env").write_text((self.target/"config/app.env").read_text()+"EXTRA=change\n")
  with patch.object(s,"start") as start:self.assertRaises(s.c.CleanupError,s.perform,self.target,p["plan_hash"],self.pw);start.assert_not_called()
 def test_upgrade_needs_recovery_password_before_stopping_services(self):
  self.initialize();self.mark_database()
  with patch.object(s.c,"stop_instance") as stop:
   self.assertRaises(s.c.CleanupError,self.perform);stop.assert_not_called()
 def test_backup_failure_never_starts_upgrade(self):
  self.initialize();self.mark_database();i=self.fake_runtime()
  with patch.object(s.m,"Instance",return_value=i),patch.object(s.c,"validated_pids"),patch.object(s.c,"stop_instance"),patch.object(s,"snapshot",side_effect=s.c.CleanupError("synthetic backup failure")),patch.object(s,"start") as start:
   self.assertRaises(s.c.CleanupError,self.perform,backup_password="synthetic-recovery-password");start.assert_not_called()
 def test_failed_upgrade_invokes_verified_rollback(self):
  self.initialize();self.mark_database();i=self.fake_runtime()
  with patch.object(s.m,"Instance",return_value=i),patch.object(s.c,"validated_pids"),patch.object(s.c,"stop_instance"),patch.object(s,"snapshot",return_value=(self.base/"backup.dmg",{})),patch.object(s,"start",side_effect=RuntimeError("synthetic")),patch.object(s,"rollback") as rollback:
   r=self.perform(backup_password="synthetic-recovery-password");self.assertEqual(r["status"],"rolled_back");rollback.assert_called_once()
 def test_only_previously_enabled_workers_restart(self):
  self.initialize();self.mark_database();i=self.fake_runtime(worker=True)
  with patch.object(s.m,"Instance",return_value=i),patch.object(s.c,"validated_pids"),patch.object(s.c,"stop_instance"),patch.object(s,"snapshot",return_value=(self.base/"backup.dmg",{})),patch.object(s,"start"):
   self.perform(backup_password="synthetic-recovery-password");i.start_node_service.assert_called_once_with("worker","server/worker.ts")
 def test_active_maintenance_blocks_upgrade(self):
  self.initialize();self.mark_database();i=self.fake_runtime();i.sql.side_effect=lambda db,query:"t" if "to_regclass" in query else "1"
  with patch.object(s.m,"Instance",return_value=i),patch.object(s.c,"validated_pids"),patch.object(s.c,"stop_instance") as stop,patch.object(s,"snapshot") as snap:
   self.assertRaises(s.c.CleanupError,self.perform,backup_password="synthetic-recovery-password");stop.assert_not_called();snap.assert_not_called()
 def test_second_installation_cannot_enter_same_lock(self):
  with s.install_lock(self.target):self.assertRaises(s.c.CleanupError,lambda: self.perform())
 def test_snapshot_password_only_uses_stdin_not_command_line(self):
  with patch.object(s.subprocess,"run",return_value=Mock(returncode=0)) as run:
   s.image_command(["create","synthetic.dmg"],"synthetic-password")
  self.assertNotIn("synthetic-password",str(run.call_args.args));self.assertEqual(run.call_args.kwargs["input"],b"synthetic-password\0")
 def test_invalid_snapshot_manifest_cannot_escape_restore_directory(self):
  self.assertRaises(s.c.CleanupError,s.verified_mount_files,self.base,{"../outside":"invalid"})
 def test_gui_cancel_does_not_install_or_stop(self):
  with patch.object(s.c,"dialog",return_value=None),patch.object(s,"perform") as perform:s.gui(self.target);perform.assert_not_called()
 def test_inspection_never_returns_secret_values(self):
  self.initialize();report=json.dumps(self.plan())
  for key,value in s.m.env_read(self.target/"config/app.env").items():
   if key in ("ADMIN_PASSWORD","BOT_API_TOKEN","MODEL_ENCRYPTION_KEY","DATABASE_URL"):self.assertNotIn(value,report)
 def test_failed_rollback_is_not_reported_as_restored(self):
  self.initialize();self.mark_database();i=self.fake_runtime()
  with patch.object(s.m,"Instance",return_value=i),patch.object(s.c,"validated_pids"),patch.object(s.c,"stop_instance"),patch.object(s,"snapshot",return_value=(self.base/"backup.dmg",{})),patch.object(s,"start",side_effect=RuntimeError("synthetic")),patch.object(s,"rollback",side_effect=RuntimeError("synthetic restore failure")):
   r=self.perform(backup_password="synthetic-recovery-password");self.assertEqual(r["status"],"needs_restore")
 def test_gui_can_choose_registered_previous_installation_without_creating_new_default(self):
  self.initialize();new_default=self.base/"new-default"
  with patch.object(s.c,"read_registry",return_value=[{"target":str(self.target),"bundle":str(s.BUNDLE)}]),patch.object(s.c,"choose",return_value="继续使用："+str(self.target)),patch.object(s.c,"dialog",return_value=None) as dialog,patch.object(s,"perform") as perform:
   s.gui(new_default);perform.assert_not_called();self.assertIn(str(self.target),dialog.call_args.args[1]);self.assertFalse(new_default.exists())
 def test_gui_running_from_dmg_explains_copy_before_touching_data(self):
  with patch.object(s,"BUNDLE",Path("/Volumes/GroupDesk/GroupDesk.app/Contents/Resources/bundle")),patch.object(s.c,"dialog",return_value=None),patch.object(s,"inspect") as inspect:
   s.gui(self.target);inspect.assert_not_called()

 def test_worker_restart_failure_does_not_rollback_a_successful_upgrade(self):
  self.initialize();self.mark_database();i=self.fake_runtime(worker=True);i.start_node_service.side_effect=RuntimeError("synthetic worker start failure")
  with patch.object(s.m,"Instance",return_value=i),patch.object(s.c,"validated_pids"),patch.object(s.c,"stop_instance"),patch.object(s,"snapshot",return_value=(self.base/"backup.dmg",{})),patch.object(s,"start"),patch.object(s,"rollback") as rollback:
   result=self.perform(backup_password="synthetic-recovery-password");self.assertEqual(result["status"],"ready_tasks_pending");rollback.assert_not_called()

 def test_missing_previously_used_site_database_is_never_recreated(self):
  self.initialize();self.mark_database("0.1.0-standalone-20261203-r2");i=self.fake_runtime();i.root=self.target;i.sql.side_effect=None;i.sql.return_value="0"
  with patch.object(s.m,"Instance",return_value=i):
   self.assertRaises(RuntimeError,s.m.up,argparse.Namespace(target=str(self.target),node_bin=None,postgres_bin=None,workers=False));i.sql_stdin.assert_not_called()
 def test_half_created_role_can_finish_first_database_without_resetting_config(self):
  self.initialize();i=self.fake_runtime();i.root=self.target;i.appenv=s.m.env_read(self.target/"config/app.env")
  i.sql.side_effect=lambda db,query:"1" if "pg_roles" in query else "0"
  before=(self.target/"config/app.env").read_bytes()
  with patch.object(s.m,"Instance",return_value=i):
   s.m.up(argparse.Namespace(target=str(self.target),node_bin=None,postgres_bin=None,workers=False))
  statement=i.sql_stdin.call_args.args[1];self.assertTrue(statement.startswith(b"ALTER ROLE groupdesk"));self.assertIn(b"CREATE DATABASE groupdesk",statement);self.assertEqual(before,(self.target/"config/app.env").read_bytes())

if __name__=="__main__":unittest.main()

