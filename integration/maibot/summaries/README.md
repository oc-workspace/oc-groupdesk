# 总结运行端

summary_runtime.py处理群命令、Reader来源和逐段发送。开始提示由控制面在已创建且仍活动的原命令任务上给出notify_started/start_notice_text；本地按任务ID预留发送。重复命令、恢复和未知回执不能盲重发。提示不调用大模型，原生@基于Reader已核实的群和成员ID，不能核实则引用原命令。

只更新后台不会自动安装旧机器人上的新模块。部署必须使用已审阅并合入生产PR的源码；本次Tatsumi安装使用的旧模块基线SHA256为aaa92575b29beecb94dde0e7ae7441e68eb04424895080daeac3b08f91d57e26。

deploy-start-notice.py支持--bot（32位机器人ID）、--release（生产40位提交）、--baseline（该实例审核后的旧模块SHA256）以及--check。先预检，再部署。它只替换limits/summary_runtime.py，备份原模块/清单/控制状态和SQLite账本，暂停新入场并等待活动模型任务，重启桥接后核验健康、微信PID与模型启动时间，并比较恢复控制设置；失败回滚代码而非实时账本。未知源码或用户暂停不覆盖。

新的源码必须通过运行端合成回归与后台命令集成测试；验证过程不对真实群发测试消息。此目录旧deploy-native.py面向历史root2固定实例，不能用于当前多机器人树莓派部署。
