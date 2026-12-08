#!/bin/sh
# Startet die App als PUID/PGID, damit neue Dateien in der Library
# dem richtigen Benutzer gehören. Mit PUID=0 läuft alles als root.
set -e

mkdir -p "$AVC_DATA_DIR"

if [ "$(id -u)" != "0" ] || [ "${PUID:-0}" = "0" ]; then
    exec "$@"
fi

if ! getent group "$PGID" >/dev/null; then
    groupadd -g "$PGID" avc
fi
if ! getent passwd "$PUID" >/dev/null; then
    useradd -u "$PUID" -g "$PGID" -M -d /config -s /usr/sbin/nologin avc
fi
USER_NAME="$(getent passwd "$PUID" | cut -d: -f1)"

# Zugriff auf GPU-Geräte: Benutzer in die Gruppen der Render-Devices aufnehmen
for dev in /dev/dri/renderD* /dev/dri/card*; do
    [ -e "$dev" ] || continue
    gid="$(stat -c %g "$dev")"
    grp="$(getent group "$gid" | cut -d: -f1)"
    if [ -z "$grp" ]; then
        grp="gpu$gid"
        groupadd -g "$gid" "$grp"
    fi
    usermod -aG "$grp" "$USER_NAME"
done

chown -R "$PUID:$PGID" "$AVC_DATA_DIR"
exec gosu "$USER_NAME" "$@"
