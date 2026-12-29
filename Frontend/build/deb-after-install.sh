#!/bin/bash
# DevAgent Studio deb 安装后脚本（适配 UOS/Deepin 等国产系统）。
# 背景：electron-builder 默认 after-install 用 `unshare --user true` 探测用户命名空间，
# 但 dpkg 执行该脚本时是 root，探测恒为成功，会误走 0755 分支；且 deb 内文件所有者是
# 构建用户而非 root，默认脚本只 chmod 不 chown。两者叠加导致启动时 Chromium 报
# "SUID sandbox helper ... must be owned by root and has mode 4755"。
# 这里无条件修正 chrome-sandbox 为 root:root 4755，并保留默认脚本的其它收尾行为。
# 注意：本文件会被 electron-builder 做宏替换处理，请勿包含 "$" 后跟花括号字母的占位写法。

# 登记 /usr/bin 快捷命令（与 electron-builder 默认模板一致）。
if type update-alternatives 2>/dev/null >&1; then
    if [ -L '/usr/bin/devagentstudio' -a -e '/usr/bin/devagentstudio' -a "`readlink '/usr/bin/devagentstudio'`" != '/etc/alternatives/devagentstudio' ]; then
        rm -f '/usr/bin/devagentstudio'
    fi
    update-alternatives --install '/usr/bin/devagentstudio' 'devagentstudio' '/opt/DevAgentStudio/devagentstudio' 100 || ln -sf '/opt/DevAgentStudio/devagentstudio' '/usr/bin/devagentstudio'
else
    ln -sf '/opt/DevAgentStudio/devagentstudio' '/usr/bin/devagentstudio'
fi

# SUID sandbox：强制 root:root 4755，保证 Chromium 沙箱可启动。
if [ -f '/opt/DevAgentStudio/chrome-sandbox' ]; then
    chown root:root '/opt/DevAgentStudio/chrome-sandbox'
    chmod 4755 '/opt/DevAgentStudio/chrome-sandbox'
fi

# 刷新 MIME 与桌面数据库。
if hash update-mime-database 2>/dev/null; then
    update-mime-database /usr/share/mime || true
fi

if hash update-desktop-database 2>/dev/null; then
    update-desktop-database /usr/share/applications || true
fi

# 刷新图标主题缓存，否则 UOS/Deepin 应用菜单可能不显示新安装的图标。
if hash gtk-update-icon-cache 2>/dev/null; then
    gtk-update-icon-cache -f /usr/share/icons/hicolor || true
    gtk-update-icon-cache -f /usr/share/icons/deepin || true
fi