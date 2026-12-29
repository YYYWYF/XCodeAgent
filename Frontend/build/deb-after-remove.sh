#!/bin/bash
# DevAgent Studio deb 卸载后清理脚本（与 deb-after-install.sh 配套）。
# 注意：本文件会被 electron-builder 做宏替换处理，请勿包含 "$" 后跟花括号字母的占位写法。

# 仅在真正卸载（remove/purge）时移除快捷命令与兜底图标，避免覆盖升级过程出现瞬态缺失。
if [ "$1" = "remove" ] || [ "$1" = "purge" ] || [ -z "$1" ]; then
    if type update-alternatives >/dev/null 2>&1; then
        update-alternatives --remove 'devagentstudio' '/opt/DevAgentStudio/devagentstudio' || true
    fi
    if [ -L '/usr/bin/devagentstudio' ] && [ "$(readlink '/usr/bin/devagentstudio')" = '/opt/DevAgentStudio/devagentstudio' ]; then
        rm -f '/usr/bin/devagentstudio'
    fi
    if [ -L '/usr/share/pixmaps/devagentstudio.png' ]; then
        rm -f '/usr/share/pixmaps/devagentstudio.png' || true
    fi
fi

# 刷新桌面与图标缓存。
if hash update-desktop-database 2>/dev/null; then
    update-desktop-database /usr/share/applications || true
fi
if hash gtk-update-icon-cache 2>/dev/null; then
    for theme_dir in /usr/share/icons/hicolor /usr/share/icons/bloom /usr/share/icons/bloom-classic /usr/share/icons/bloom-dark /usr/share/icons/deepin; do
        if [ -d "$theme_dir" ]; then
            gtk-update-icon-cache -q -t -f "$theme_dir" || true
        fi
    done
fi
