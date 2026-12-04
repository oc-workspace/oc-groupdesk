import Cocoa
import ApplicationServices
struct UIProblem:Error {let code:String}
func attr(_ e:AXUIElement,_ n:String)->CFTypeRef?{var v:CFTypeRef?;return AXUIElementCopyAttributeValue(e,n as CFString,&v) == .success ? v:nil}
func text(_ e:AXUIElement,_ n:String)->String{attr(e,n) as? String ?? ""}
func children(_ e:AXUIElement)->[AXUIElement]{attr(e,kAXChildrenAttribute) as? [AXUIElement] ?? []}
func point(_ e:AXUIElement,_ name:String)->CGPoint?{guard let value=attr(e,name),CFGetTypeID(value)==AXValueGetTypeID() else{return nil};var p=CGPoint.zero;return AXValueGetValue(value as! AXValue,.cgPoint,&p) ? p:nil}
func size(_ e:AXUIElement)->CGSize?{guard let value=attr(e,kAXSizeAttribute),CFGetTypeID(value)==AXValueGetTypeID() else{return nil};var s=CGSize.zero;return AXValueGetValue(value as! AXValue,.cgSize,&s) ? s:nil}
func rect(_ e:AXUIElement)->CGRect?{guard let p=point(e,kAXPositionAttribute),let s=size(e) else{return nil};return CGRect(origin:p,size:s)}
func nodes(_ e:AXUIElement,_ depth:Int=0,_ budget:inout Int)->[AXUIElement]{
 budget-=1;if depth>14||budget<0{return []}
 let role=text(e,kAXRoleAttribute)
 if [kAXTextAreaRole,kAXTextFieldRole].contains(role){return [e]}
 return [e]+children(e).flatMap{nodes($0,depth+1,&budget)}
}
func value(_ e:AXUIElement)->String{let v=text(e,kAXValueAttribute);return v.isEmpty ? text(e,kAXTitleAttribute):v}
func exactHeader(_ window:AXUIElement,_ frame:CGRect,_ chat:String)->Bool{
 var budget=1500
 return nodes(window,0,&budget).contains{e in
  guard [kAXStaticTextRole,"AXHeading"].contains(text(e,kAXRoleAttribute)),value(e)==chat,let r=rect(e) else{return false}
  return r.minX>frame.minX+frame.width*0.2 && r.minY<frame.minY+frame.height*0.13
 }
}
func focusAndSearch(_ window:AXUIElement,_ chat:String)throws{
 var budget=1200
 let all=nodes(window,0,&budget)
 let fields=all.filter{e in
  let label=(text(e,kAXDescriptionAttribute)+" "+text(e,kAXPlaceholderValueAttribute)).lowercased()
  return [kAXTextFieldRole,"AXSearchField"].contains(text(e,kAXRoleAttribute))&&(label.contains("搜索")||label.contains("search"))
 }
 guard fields.count==1 else{throw UIProblem(code:"search_layout_unavailable")}
 let search=fields[0]
 guard AXUIElementSetAttributeValue(search,kAXFocusedAttribute as CFString,kCFBooleanTrue) == .success,
       AXUIElementSetAttributeValue(search,kAXValueAttribute as CFString,chat as CFString) == .success else{throw UIProblem(code:"search_not_accessible")}
 Thread.sleep(forTimeInterval:0.7);try requireBoundAccount();budget=1200
 let results=nodes(window,0,&budget).filter{e in
  guard [kAXRowRole,kAXButtonRole].contains(text(e,kAXRoleAttribute)) else{return false}
  var subBudget=30
  return nodes(e,0,&subBudget).contains{value($0)==chat}
 }
 guard results.count==1 else{throw UIProblem(code:"group_search_ambiguous")}
 try requireBoundAccount()
 guard AXUIElementPerformAction(results[0],kAXPressAction as CFString) == .success else{throw UIProblem(code:"group_selection_unavailable")}
 Thread.sleep(forTimeInterval:0.5)
}
func preflight(_ chat:String)throws->[String:Any]{
 guard AXIsProcessTrusted() else{throw UIProblem(code:"accessibility_required")}
 guard let session=CGSessionCopyCurrentDictionary() as? [String:Any],session["CGSSessionScreenIsLocked"] as? Bool != true else{throw UIProblem(code:"screen_locked")}
 let apps=NSRunningApplication.runningApplications(withBundleIdentifier:"com.tencent.xinWeChat")
 guard apps.count==1,let app=apps.first else{throw UIProblem(code:"wechat_login_required")}
 try requireBoundAccount(app.processIdentifier)
 let root=AXUIElementCreateApplication(app.processIdentifier)
 let windows=attr(root,kAXWindowsAttribute) as? [AXUIElement] ?? []
 let mains=windows.filter{["微信","WeChat","Weixin"].contains(text($0,kAXTitleAttribute))}
 guard mains.count==1,let window=mains.first,let frame=rect(window),
       attr(window,kAXMinimizedAttribute) as? Bool == false,
       windows.allSatisfy({attr($0,kAXModalAttribute) as? Bool != true}) else{throw UIProblem(code:"wechat_main_window_required")}
 try requireBoundAccount(app.processIdentifier)
 if !exactHeader(window,frame,chat){_ = app.activate(options:[.activateAllWindows]);try focusAndSearch(window,chat)}
 try requireBoundAccount(app.processIdentifier)
 guard exactHeader(window,frame,chat) else{throw UIProblem(code:"target_group_not_verified")}
 var budget=1500
 let inputs=nodes(window,0,&budget).filter{e in
  guard text(e,kAXRoleAttribute)==kAXTextAreaRole,let r=rect(e) else{return false}
  return r.minX>=frame.minX+frame.width*0.2&&r.minY>=frame.minY+frame.height*0.45&&r.minY<=frame.minY+frame.height*0.88&&r.width>100&&r.height>35
 }
 guard inputs.count==1,let input=inputs.first,let r=rect(input),value(input).trimmingCharacters(in:.whitespacesAndNewlines).isEmpty else{throw UIProblem(code:"composer_not_empty_or_not_accessible")}
 let top=(r.minY-frame.minY)/frame.height
 return ["status":"ready","composer_top":top,"target_verified":true]
}
@main struct Main{
 static func main(){
  do{
   let args=CommandLine.arguments
   let result:[String:Any]
   if args.count==2&&args[1]=="self-test"{result=["status":"ready","self_test":accountGuardSelfTest()]}
   else if args.count==2&&args[1]=="permissions"{
    _ = AXIsProcessTrustedWithOptions([kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String:true] as CFDictionary)
    result=["status":"permission_required","accessibility":AXIsProcessTrusted()]
   }
   else{guard args.count==5&&args[1]=="preflight"&&args[3]=="--account-guard",!args[2].isEmpty,args[2].count<=200 else{throw UIProblem(code:"invalid_arguments")};result=try preflight(args[2])}
   print(String(data:try JSONSerialization.data(withJSONObject:result,options:.sortedKeys),encoding:.utf8)!)
  }catch{let code=(error as? UIProblem)?.code ?? "ui_unavailable";print("{\"status\":\"blocked\",\"error\":\"\(code)\"}");exit(1)}
 }
}
