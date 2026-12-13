# 系统与服务故障处置 SOP

## 症状：DNS 客户端服务反复停止

执行只读工具 service_status(service=Dnscache) 确认状态。
若为 STOPPED，执行 L1 工具 restart_safe_service(service=Dnscache) 重启，复检。
反复停止可能是系统文件损坏或第三方软件冲突，提示运行 L2 工具 sfc_scan。

## 症状：DHCP 客户端服务停止 / 无法自动获取 IP

执行 service_status(service=Dhcp) 确认，停止则执行 restart_safe_service(service=Dhcp)。
该服务停止会直接导致无法自动获取 IP 地址。

## 症状：系统文件损坏 / 事件日志报 Winlogon 错误

判定系统文件疑似损坏。执行 L2 工具 sfc_scan（sfc /scannow）扫描并修复。
该操作耗时较长（10-30 分钟）且需管理员权限，属于中风险，需人工确认。
若 SFC 无法修复，可提示用户运行 DISM /Online /Cleanup-Image /RestoreHealth（注意该命令可能需要联网）。

## 症状：磁盘空间不足 / C 盘标红

执行只读工具 disk_space 查看各盘剩余空间百分比。
低于 10% 时执行 L1 工具 clear_temp_files 清理临时文件。
清理后仍不足，提示用户手动清理或转移大文件（不自动删除用户文件）。

## 安全原则

- 只清理 %TEMP% 目录，绝不删除用户文档、下载、桌面文件
- 系统文件修复（SFC/DISM）只提示，不自动执行
- 注册表、引导修复类操作不提供自动工具，只生成人工步骤
