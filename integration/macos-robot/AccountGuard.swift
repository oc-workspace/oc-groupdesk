import Foundation
import Darwin
enum AccountGuardError:Error {case unavailable}
func guardJSON(_ path:String)throws->[String:Any] {
 let attrs=try FileManager.default.attributesOfItem(atPath:path)
 guard attrs[.type] as? FileAttributeType == .typeRegular,
       (attrs[.ownerAccountID] as? NSNumber)?.uint32Value == getuid(),
       ((attrs[.posixPermissions] as? NSNumber)?.intValue ?? 0o777)&0o077 == 0 else {throw AccountGuardError.unavailable}
 let data=try Data(contentsOf:URL(fileURLWithPath:path))
 guard data.count<=16384,let value=try JSONSerialization.jsonObject(with:data) as? [String:Any] else {throw AccountGuardError.unavailable}
 return value
}
func guardCommand(_ executable:String,_ arguments:[String])throws->String {
 let process=Process(),output=Pipe()
 process.executableURL=URL(fileURLWithPath:executable);process.arguments=arguments
 process.standardOutput=output;process.standardError=FileHandle.nullDevice
 try process.run()
 let data=output.fileHandleForReading.readDataToEndOfFile();process.waitUntilExit()
 guard process.terminationStatus==0,data.count<=2_000_000,let text=String(data:data,encoding:.utf8) else {throw AccountGuardError.unavailable}
 return text
}
func guardAccounts(_ output:String,_ root:String)->Set<String> {
 let prefix=URL(fileURLWithPath:root).standardizedFileURL.path+"/"
 var accounts=Set<String>()
 for line in output.split(separator:"\n") {
  guard line.hasPrefix("n"+prefix) else {continue}
  let fields=line.dropFirst(1+prefix.count).split(separator:"/")
  if fields.count>2&&fields[1]=="db_storage" {accounts.insert(String(fields[0]))}
 }
 return accounts
}
func requireBoundAccount(_ target:pid_t?=nil)throws {
 guard let index=CommandLine.arguments.firstIndex(of:"--account-guard"),index+1<CommandLine.arguments.count else {throw AccountGuardError.unavailable}
 let file=CommandLine.arguments[index+1],config=try guardJSON(file)
 guard let pid=config["pid"] as? Int,pid>1,target==nil||pid==Int(target!),
       let account=config["account"] as? String,
       account.range(of:"^[A-Za-z0-9_-]{1,128}$",options:.regularExpression) != nil,
       let root=config["data_root"] as? String,root.hasPrefix("/"),
       let started=config["started"] as? String,
       let generation=config["generation"] as? String,let binding=config["binding"] as? String else {throw AccountGuardError.unavailable}
 let leasePath=URL(fileURLWithPath:file).deletingLastPathComponent().appendingPathComponent("account-session.json").path
 let lease=try guardJSON(leasePath),age=Date().timeIntervalSince1970-(lease["checked_at"] as? Double ?? 0)
 guard lease["ready"] as? Bool == true,age>=0&&age<10,
       lease["generation"] as? String==generation,lease["binding"] as? String==binding,
       lease["pid"] as? Int==pid,lease["started"] as? String==started else {throw AccountGuardError.unavailable}
 let identity=try guardCommand("/bin/ps",["-p",String(pid),"-o","uid=,lstart="]).trimmingCharacters(in:.whitespacesAndNewlines)
 let fields=identity.split(maxSplits:1,whereSeparator:{$0.isWhitespace})
 guard fields.count==2,UInt32(fields[0])==getuid(),String(fields[1])==started else {throw AccountGuardError.unavailable}
 let handles=try guardCommand("/usr/sbin/lsof",["-nP","-Fn","-p",String(pid)])
 guard guardAccounts(handles,root)==[account] else {throw AccountGuardError.unavailable}
}
func accountGuardSelfTest()->Bool {
 guard guardAccounts("n/test/robot/db_storage/message/a.db\n","/test")==["robot"] else{return false}
 guard guardAccounts("n/test/robot/db_storage/a.db\nn/test/daily/db_storage/a.db\n","/test")==["robot","daily"] else{return false}
 return guardAccounts("n/test-other/daily/db_storage/a.db\n","/test").isEmpty
}
