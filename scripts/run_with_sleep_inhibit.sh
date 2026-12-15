#!/usr/bin/env bash
# Ejecuta un comando bajo un inhibidor de suspensión logind si está disponible.
#
# systemd-inhibit exige una sesión activa (polkit): en un arranque recién hecho
# con el equipo en la pantalla de login (user manager con linger, sin sesión de
# usuario) sale con código 1 SIN ejecutar el comando. El queue worker no puede
# morir ahí: se intenta inhibir y, si no se puede, se ejecuta el comando igual.
set -euo pipefail

if [ "$#" -eq 0 ]; then
	echo "usage: $0 <command> [args...]" >&2
	exit 2
fi

if systemd-inhibit --what=sleep --who=red-pill --why='resumable job steps in flight' true 2>/dev/null; then
	exec systemd-inhibit --what=sleep --who=red-pill --why='resumable job steps in flight' "$@"
fi

echo "[sleep-inhibit] no disponible (¿sin sesión activa?); ejecutando sin inhibidor" >&2
exec "$@"
