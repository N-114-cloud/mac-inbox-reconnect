# 在 Mac 上准备收件箱

Mac 自带 SMB 文件共享，无需安装程序。让两台电脑连到允许设备互访的可信局域网，设置和传输期间保持 Mac 唤醒。

## 1. 选一个文件夹和一个账户

- 在 Mac 桌面新建空文件夹 `MacInbox`。如果桌面已开启 [iCloud 同步](https://support.apple.com/zh-cn/109344)，希望文件只留在本地，可在访达中选择「前往 → 个人」，直接在这里新建文件夹，再把它拖到访达边栏以便打开。
- 推荐在「系统设置 → 用户与群组 → 添加用户」中[新建「仅限共享」账户](https://support.apple.com/zh-cn/guide/mac-help/mchl3e281fc9/mac)。记住**账户名称**和密码，稍后在 Windows 中登录时使用。管理员账户可能访问整台 Mac，建议使用专用账户。

## 2. 允许笔记本读写

1. 打开「系统设置 → 通用 → 共享」。记下窗口底部的[本地主机名](https://support.apple.com/zh-cn/guide/mac-help/mchlp1177/mac)，包括 `.local` 后缀，例如 `Studio-Mac.local`。
2. 点「文件共享」旁的 ⓘ，打开「文件共享」。在「共享文件夹」下点 ＋，只添加刚建的文件夹，记下列表中的名称，例如 `MacInbox`。无需共享整个桌面或开启全盘访问。
3. 选中该文件夹，在「用户」下点 ＋ 添加专用账户，权限选「读与写」。对这个新文件夹，将「所有人」设为「无法访问」，不要允许客人访问。已有其他共享时，也检查专用账户能否访问不相关的资料。[Apple 文件夹权限说明](https://support.apple.com/zh-cn/guide/mac-help/mh17131/mac)
4. 点「选项」，打开「使用 SMB 来共享文件和文件夹」。在「Windows 文件共享」下勾选专用账户，按提示输入该账户的密码，点「完成」。[Apple SMB 设置说明](https://support.apple.com/zh-cn/guide/mac-help/mh14107/mac)

## 3. 在 Windows 确认路径

按 `Win + E`，在文件资源管理器地址栏输入下方路径。把示例中的主机名和文件夹名换成上一步记录的值，开头保留两个反斜杠。

```text
\\Studio-Mac.local\MacInbox
```

如果已有共享文件夹 `Transfer`，收件箱是其中的子目录 `Incoming`，可直接用 `\\Studio-Mac.local\Transfer\Incoming`。指向子目录不会收窄账户对上层共享的访问权限。

按提示使用 Mac 上的专用账户登录，仅在自己的笔记本上保存凭据。先从 Windows 复制一份无关紧要的小文件到收件箱，在 Mac 上打开检查。再从 Mac 放入另一份测试文件，确认 Windows 能读到。完成后回到[安装说明](../README.md)。

> 两台电脑访问同一份文件。在任一端修改或删除，另一端也会受到影响。重要资料请另行备份。

## 停止共享

待传输完成后，在 Mac 的「共享文件夹」列表选中本次添加的文件夹，点 − 移除共享，保留访达里的原文件。若专用账户不再用于其他共享，请先在「选项 → Windows 文件共享」取消勾选该账户。确认没有其他使用者需要 SMB 后，再关闭 SMB 和文件共享。[Apple 停用说明](https://support.apple.com/zh-cn/guide/mac-help/mh14107/mac)
