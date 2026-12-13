# 网络故障处置 SOP

## 症状：WiFi 显示已连接但无法上网

先执行只读诊断：network_config、dns_resolve、ping_gateway(target=223.5.5.5)。
若 ping 网关通但 dns_resolve 失败，执行 L1 工具 flush_dns，复检 dns_resolve。
若 ping 网关不通，执行 L1 工具 release_renew_ip 重新获取地址，复检 ping_gateway。
若 DNS 客户端服务停止，执行 L1 工具 restart_safe_service(service=Dnscache)。
以上均无效时，提示用户执行 L2 工具 reset_winsock 并重启电脑（需确认）。

## 症状：DNS 解析失败 / 网页打不开但 QQ 能上

典型 DNS 故障。执行 flush_dns 刷新缓存后复检。
若反复出现，检查是否设置了错误的 DNS 服务器，可手动改用公共 DNS（223.5.5.5 / 119.29.29.29）。
nslookup 返回 "Can't find" 或 "找不到" 即为解析失败。

## 症状：IP 冲突 / 自动获取地址失败

执行 release_renew_ip 释放并续租 DHCP 地址。
若无效，检查路由器 DHCP 服务是否正常，或改为静态 IP（需人工操作）。

## 症状：网络协议栈异常 / 错误代码 10013 10022

事件日志出现 Winsock 相关错误时，判定 Winsock 疑似损坏。
执行 L2 工具 reset_winsock（netsh winsock reset），提示用户重启电脑生效。
注意：重置后需重启，属于中风险操作，必须人工确认。

## 诊断命令说明

- ipconfig /all：查看完整网络配置（IP、网关、DNS、MAC）
- ping -n 2 223.5.5.5：测试外网连通性，返回 TTL= 表示通
- nslookup www.qq.com：测试 DNS 解析
- netsh winsock reset：重置网络套接字（需重启）
