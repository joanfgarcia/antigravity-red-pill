#!/bin/bash
set -euo pipefail

# 🛰️ Red Pill Sovereign Upgrade Tool (v7.1.0)
# This script automates the synchronization and migration of the Bünker.

RED='\033[0;31m'
GREEN='\033[0;32m'
BLUE='\033[0;34m'
YELLOW='\033[1;33m'
NC='\033[0m'

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

function print_help {
	echo -e "${BLUE}🛰️ Red Pill Sovereign Upgrade Tool${NC}"
	echo -e "Uso: ./scripts/upgrade.sh --mode <dev|user> [opciones]"
	echo -e ""
	echo -e "Opciones:"
	echo -e "  ${GREEN}--mode dev${NC}           Actualización vía git pull origin (Perfil Core / Developer)"
	echo -e "  ${GREEN}--mode user${NC}          Actualización vía ZIP local y rsync (Perfil Titanium / Morpheus)"
	echo -e "  ${GREEN}--zip <path>${NC}         Ruta absoluta o relativa al archivo .zip (requerido si --mode user)"
	echo -e "  ${GREEN}--auto${NC}               Omitir confirmaciones interactivas"
	echo -e "  ${GREEN}--help${NC}               Mostrar esta ayuda"
	echo -e ""
}

MODE=""
ZIP_PATH=""
AUTO_MODE=false

while [[ "$#" -gt 0 ]]; do
	case $1 in
		--mode)
			if [[ -z "${2:-}" ]]; then
				echo -e "${RED}[ERROR] Falta el argumento para --mode${NC}"
				exit 1
			fi
			MODE="$2"
			shift
			;;
		--zip)
			if [[ -z "${2:-}" ]]; then
				echo -e "${RED}[ERROR] Falta el argumento para --zip${NC}"
				exit 1
			fi
			ZIP_PATH="$2"
			shift
			;;
		--auto)
			AUTO_MODE=true
			;;
		--help|-h)
			print_help
			exit 0
			;;
		*)
			echo -e "${RED}Parámetro desconocido: $1${NC}"
			print_help
			exit 1
			;;
	esac
	shift
done

if [[ -z "$MODE" ]]; then
	echo -e "${RED}[ERROR] Debes especificar un modo: --mode dev o --mode user${NC}"
	print_help
	exit 1
fi

if [[ "$MODE" != "dev" && "$MODE" != "user" ]]; then
	echo -e "${RED}[ERROR] Debes especificar un modo válido: --mode dev o --mode user${NC}"
	print_help
	exit 1
fi

if [[ "$MODE" == "user" && -z "$ZIP_PATH" ]]; then
	echo -e "${RED}[ERROR] El modo 'user' requiere especificar la ruta del ZIP: --zip <path>${NC}"
	print_help
	exit 1
fi

echo -e "${BLUE}--- Iniciando Sincronización Soberana (Upgrade) ---${NC}"
cd "$REPO_ROOT"

# 1. Code Sync
if [[ "$MODE" == "dev" ]]; then
	if [ -d ".git" ]; then
		echo -e "${YELLOW}Detectado repositorio Git. Sincronizando con el origen (Modo Dev)...${NC}"
		git fetch origin
		CURRENT_BRANCH=$(git rev-parse --abbrev-ref HEAD)
		echo -e "Rama actual: ${GREEN}$CURRENT_BRANCH${NC}"
		
		if [ "$AUTO_MODE" = false ]; then
			read -p "¿Deseas ejecutar 'git pull' ahora? (y/N): " SHOULD_PULL
			if [[ "$SHOULD_PULL" =~ ^[Yy]$ ]]; then
				git pull origin "$CURRENT_BRANCH"
			fi
		else
			git pull origin "$CURRENT_BRANCH"
		fi
	else
		echo -e "${RED}[ERROR] No se detectó repositorio Git pero se especificó --mode dev.${NC}"
		exit 1
	fi
elif [[ "$MODE" == "user" ]]; then
	if [ ! -f "$ZIP_PATH" ]; then
		echo -e "${RED}[ERROR] No se encuentra el archivo ZIP en: $ZIP_PATH${NC}"
		exit 1
	fi
	
	# Private temp dir (mode 700, unpredictable name) — avoids TOCTOU/symlink attacks in
	# the shared /tmp before the subsequent rsync --delete into the repo tree.
	TEMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/rp-update.XXXXXX")"
	trap 'rm -rf "$TEMP_DIR"' EXIT
	echo -e "${BLUE}Extrayendo ZIP en directorio temporal ($TEMP_DIR)...${NC}"
	unzip -q "$ZIP_PATH" -d "$TEMP_DIR/"
	
	# Find the actual root inside the extracted zip.
	# If the ZIP was packed with a single root directory (e.g. GitHub ZIP), we use that directory.
	# Otherwise, if there are files or multiple directories at the root, we use the temp directory.
	TOP_LEVEL_COUNT=$(find "$TEMP_DIR" -mindepth 1 -maxdepth 1 | wc -l)
	TOP_LEVEL_DIR_COUNT=$(find "$TEMP_DIR" -mindepth 1 -maxdepth 1 -type d | wc -l)
	if [ "$TOP_LEVEL_COUNT" -eq 1 ] && [ "$TOP_LEVEL_DIR_COUNT" -eq 1 ]; then
		EXTRACTED_ROOT=$(find "$TEMP_DIR" -mindepth 1 -maxdepth 1 -type d)
	else
		EXTRACTED_ROOT="$TEMP_DIR"
	fi
	
	echo -e "${YELLOW}Sincronizando código local con el contenido del ZIP (Modo User)...${NC}"
	if [ "$AUTO_MODE" = false ]; then
		read -p "¿Estás seguro de que quieres sobreescribir tu entorno con rsync --delete? (y/N): " SHOULD_RSYNC
		if [[ ! "$SHOULD_RSYNC" =~ ^[Yy]$ ]]; then
			echo -e "${RED}Operación abortada por el usuario.${NC}"
			rm -rf "$TEMP_DIR"
			exit 0
		fi
	fi
	
	rsync -a --delete \
		--exclude='.git/' \
		--exclude='.env' \
		--exclude='.local/' \
		--exclude='.config/' \
		--exclude='.venv/' \
		--exclude='3rdparty/' \
		--exclude='__pycache__/' \
		--exclude='*.pyc' \
		--exclude='.agent/' \
		--exclude='storage/' \
		"$EXTRACTED_ROOT/" "$REPO_ROOT/"
	
	rm -rf "$TEMP_DIR"
	echo -e "${GREEN}✓ Código actualizado con éxito vía ZIP. Se recomienda revisar 'git status' y hacer commit.${NC}"
fi

# 2. WORKSPACE_ROOT & Environment Check
if [ -f "$HOME/.config/red-pill/.env" ]; then
	set -a
	source "$HOME/.config/red-pill/.env"
	set +a
	if [[ "${WORKSPACE_ROOT:-}" == "~"* ]]; then
		WORKSPACE_ROOT="${WORKSPACE_ROOT/#\~/$HOME}"
	fi
fi

# 3. Rogue Tilde Cleanup
if [ -d "$REPO_ROOT/~" ]; then
	echo -e "${YELLOW}Detectado árbol ~/ literal en el repo (Bug v6.3.3). Limpiando...${NC}"
	rm -rf "$REPO_ROOT/~"
	echo -e "${GREEN}✓ Directorio espurio ~/ eliminado.${NC}"
fi

# 3.5 Services Manifest Update
CONFIG_DIR=""
if command -v python3 &> /dev/null; then
	CONFIG_DIR=$(python3 -c "import sys; sys.path.insert(0, './src'); from red_pill.core.paths import get_config_dir; print(get_config_dir())" 2>/dev/null || true)
fi
if [ -z "$CONFIG_DIR" ]; then
	CONFIG_DIR="$HOME/.config/red-pill"
fi
if [ -f "$REPO_ROOT/examples/services.yaml" ]; then
	echo -e "${BLUE}Sincronizando manifiesto de servicios (services.yaml)...${NC}"
	mkdir -p "$CONFIG_DIR"
	if [ -f "$CONFIG_DIR/services.yaml" ]; then
		if ! cmp -s "$REPO_ROOT/examples/services.yaml" "$CONFIG_DIR/services.yaml"; then
			cp "$CONFIG_DIR/services.yaml" "$CONFIG_DIR/services.yaml.bak"
			echo -e "${YELLOW}Respaldado services.yaml previo en services.yaml.bak${NC}"
			cp "$REPO_ROOT/examples/services.yaml" "$CONFIG_DIR/services.yaml"
			echo -e "${GREEN}✓ Manifiesto services.yaml actualizado.${NC}"
		fi
	else
		cp "$REPO_ROOT/examples/services.yaml" "$CONFIG_DIR/services.yaml"
		echo -e "${GREEN}✓ Manifiesto services.yaml instalado en configuración.${NC}"
	fi
fi

# 3.6 Workspace registry seed (copy-if-absent — NEVER overwrite the operator's access flags)
if [ -f "$REPO_ROOT/examples/workspaces.yaml" ] && [ ! -f "$CONFIG_DIR/workspaces.yaml" ]; then
	mkdir -p "$CONFIG_DIR"
	cp "$REPO_ROOT/examples/workspaces.yaml" "$CONFIG_DIR/workspaces.yaml"
	echo -e "${GREEN}✓ Registro de workspaces sembrado (workspaces.yaml). Edítalo o usa 'red-pill workspace enable'.${NC}"
fi

# Raíz de temporales del arnés (docs/CORE/MEDIA_MODELS.md): ~/tmp por defecto; .env la sobreescribe.
RP_TMP="${RP_TMP_DIR:-$HOME/tmp}"; RP_TMP="${RP_TMP/#\~/$HOME}"; mkdir -p "$RP_TMP"

# Config curada de modelos/tareas (copy-if-absent — la copia del operador SIEMPRE gana).
# Misma lista que bunker_lifecycle.CONFIG_EXAMPLE_SEEDS (`red-pill bunker install|update`).
for seed in model_profiles model_catalog task_profiles runtimes media_profiles; do
	if [ -f "$REPO_ROOT/examples/$seed.yaml.example" ] && [ ! -e "$CONFIG_DIR/$seed.yaml" ]; then
		mkdir -p "$CONFIG_DIR"
		cp "$REPO_ROOT/examples/$seed.yaml.example" "$CONFIG_DIR/$seed.yaml"
		echo -e "${GREEN}✓ $seed.yaml sembrado desde examples/.${NC}"
	fi
done

# 3.7 Desk scaffold/refresh (DESK-001 / RECIPE-001) — same contract as install_neo.sh.
# Puesto content copy-if-absent; germen aligned with backup; prose blocks 3-way merged.
if [ -d "$REPO_ROOT/seeds/desk" ] && [ -f "$REPO_ROOT/scripts/scaffold_desk.sh" ]; then
	AGENT_CORE_DIR="${AGENT_CORE_DIR:-${WORKSPACE_ROOT:-$HOME/Documents/IA}/Agent_Core}"
	if [[ "$AGENT_CORE_DIR" == "~"* ]]; then
		AGENT_CORE_DIR="${AGENT_CORE_DIR/#\~/$HOME}"
	fi
	echo -e "${BLUE}Refrescando scaffold del desk (${AGENT_CORE_DIR})...${NC}"
	if ! REPO_ROOT="$REPO_ROOT" AGENT_CORE_DIR="$AGENT_CORE_DIR" bash "$REPO_ROOT/scripts/scaffold_desk.sh"; then
		echo -e "${YELLOW}[WARN] Desk scaffold falló; el upgrade continúa.${NC}" >&2
	fi
fi

# 4. Dependency & Migration ignition
if command -v uv &> /dev/null; then
	echo -e "${BLUE}Igniciando migración de datos y timers...${NC}"
	
	# Sync virtualenv dependencies
	echo -e "${BLUE}Sincronizando dependencias del entorno virtual (uv sync)...${NC}"
	uv sync

	# Ensure graphify (code knowledge-graph CLI) — external tool dependency, idempotent.
	if ! uv tool list 2>/dev/null | grep -q graphifyy; then
		echo -e "${BLUE}Instalando graphify (graphifyy) como herramienta externa...${NC}"
		uv tool install graphifyy || echo -e "${YELLOW}[WARN] No se pudo instalar graphifyy.${NC}"
	fi

	# Migrate Neon-Link database (inject sessions_mapping table)
	echo -e "${BLUE}Migrando base de datos de Neon-Link (AgyBridge)...${NC}"
	uv run python -m neon_link.db
	
	# Sanitize engrams
	uv run red-pill sanitize --dry-run || true

	# Sync foundational engrams and core directives (idempotent)
	echo -e "${BLUE}Actualizando directivas del Bünker y engramas de génesis (seed)...${NC}"
	uv run red-pill seed
	
	# Reinstall timers (handles XDG data dir creation and path changes)
	uv run python scripts/schedule_pulse.py --interval-hours 1
	
	# Thread Weaving (idempotent)
	uv run python scripts/thread_weave_migrate.py

	# Idioma de la capa curada (PROMPT-001 F3): set-if-missing, nunca pisa elección
	echo -e "${BLUE}Resolviendo idioma de la memoria curada (MEMENTO_PROMPT_LANGUAGE)...${NC}"
	if [ "$AUTO_MODE" = false ]; then
		uv run python scripts/migrate_prompt_language.py --ask || true
	else
		uv run python scripts/migrate_prompt_language.py || true
	fi

	# soul_memories leak cleanup (v7.4.4 — purge duplicate points from pre-fix homeostasis plugin)
	echo -e "${BLUE}Purgando duplicados de soul_memories (fix homeostasis singleton)...${NC}"
	uv run python -c "
from red_pill.plugins.trinity_homeostasis.plugin import HomeostasisPlugin
import asyncio
p = HomeostasisPlugin.__new__(HomeostasisPlugin)
from red_pill.memory import MemoryManager
p.memory_mgr = MemoryManager()
p.collection = 'soul_memories'
p._purge_leaked_duplicates()
" 2>/dev/null && echo -e "${GREEN}✓ soul_memories limpia.${NC}" || echo -e "${YELLOW}[WARN] No se pudo purgar soul_memories (Qdrant offline?).${NC}"

	# Per-workspace memory relocation (.claude/memory → .red-pill/memory, idempotente)
	echo -e "${BLUE}Migrando memoria por-workspace (.claude/memory → .red-pill/memory)...${NC}"
	uv run python scripts/migrate_memory.py || true

	# Version Sync Engram (Manual prompt for now, but ensured by guidance)
	echo -e "${GREEN}✓ Estructura interna actualizada.${NC}"

	# Sync skills to ~/.agent/skills/ and re-symlink to IDE
	AGENT_DIR="${HOME}/.agent"
	GEMINI_SKILLS="${HOME}/.gemini/antigravity/skills"
	if [ -d "$REPO_ROOT/skills" ]; then
		echo -e "${BLUE}Sincronizando Skills soberanos (IDE-Agnostic)...${NC}"
		mkdir -p "$AGENT_DIR/skills"
		RP_CMD="${UV_BIN:-$(command -v uv || echo "$HOME/.local/bin/uv")} run --no-sync --project \"$REPO_ROOT\" red-pill"
		# Skills renombrados a kebab-case (Agent Skills standard): prunear legados
		for legacy in agent_core knowledge_access context_distiller job_manager memory_manager memory_manager_template minion_delegation project_anchor_management skill_creation sovereign_handshake swarm_flow_manager workspace_memory; do
			rm -rf "$AGENT_DIR/skills/$legacy" 2>/dev/null || true
			rm -rf "$GEMINI_SKILLS/$legacy" 2>/dev/null || true
		done
		for skill_dir in "$REPO_ROOT/skills/"*/; do
			skill_name=$(basename "$skill_dir")
			# Gate por capacidad (docs/TECHNICAL/DECISION_LOG.md): no sembrar si la capability está inactiva.
			if grep -q '^capability:' "$skill_dir/SKILL.md" 2>/dev/null; then
				if ! "${UV_BIN:-uv}" run --no-sync --project "$REPO_ROOT" python -c "import sys; from red_pill.core.capabilities import skill_enabled; sys.exit(0 if skill_enabled('$skill_dir/SKILL.md') else 1)" 2>/dev/null; then
					echo -e "  ${YELLOW}skip $skill_name (capability inactiva)${NC}"; continue
				fi
			fi
			cp -r "$skill_dir" "$AGENT_DIR/skills/$skill_name"
			# ${RED_PILL_CMD} → invocación uv (el CLI no está en el PATH del harness)
			if grep -q '\${RED_PILL_CMD}' "$AGENT_DIR/skills/$skill_name/SKILL.md" 2>/dev/null; then
				sed -i "s|\${RED_PILL_CMD}|$RP_CMD|g" "$AGENT_DIR/skills/$skill_name/SKILL.md"
			fi
			if [ -d "$GEMINI_SKILLS" ]; then
				rm -rf "$GEMINI_SKILLS/$skill_name" 2>/dev/null || true
				ln -s "$AGENT_DIR/skills/$skill_name" "$GEMINI_SKILLS/$skill_name"
			fi
		done
		echo -e "${GREEN}✓ Skills sincronizados en ~/.agent/skills/.${NC}"
	fi

	# Refresh IDE injection via the plugin dispatcher (auto-detects all present IDEs)
	echo -e "${BLUE}Refrescando configuración de IDEs detectados...${NC}"
	if ! uv run python scripts/inject_cli.py --redpill-dir "$REPO_ROOT"; then
		echo -e "${RED}✗ Inyección IDE fallida. Red Pill requiere OpenCode v2.${NC}" >&2
		echo -e "${YELLOW}  Actualiza: curl -fsSL https://opencode.ai/v2/install | bash${NC}" >&2
		exit 1
	fi

	# MCP compartido (AD-018): un backend UDS para todos los clientes; los IDEs
	# usan el proxy ligero. Si falla, el reseed directo sigue disponible con
	# REDPILL_MCP_SHARED=0.
	if [ -x "$REPO_ROOT/scripts/install_mcp_service.sh" ] && command -v systemctl &>/dev/null; then
		echo -e "${BLUE}Instalando MCP compartido (AD-018)...${NC}"
		if bash "$REPO_ROOT/scripts/install_mcp_service.sh"; then
			echo -e "${GREEN}✓ MCP compartido activo.${NC}"
		else
			echo -e "${YELLOW}⚠ MCP compartido no activo; fallback directo: REDPILL_MCP_SHARED=0 + reseed.${NC}"
		fi
	fi

	# Workspace access: re-sync from the registry; if interactive (tty), offer to add more.
	if [ -t 0 ] && command -v claude &> /dev/null && [ -f "$REPO_ROOT/scripts/manage_workspaces.py" ]; then
		uv run python scripts/manage_workspaces.py enable || true
	fi

	# 5. Neon-Link Service Migration (v0.4.0 watchdog)
	# Restart neon-link to pick up sd_notify/WatchdogSec changes
	if systemctl --user is-active neon-link.service &>/dev/null; then
		echo -e "${BLUE}Reiniciando Neon-Link (v0.4.0 watchdog migration)...${NC}"
		systemctl --user restart neon-link.service
		echo -e "${GREEN}✓ Neon-Link reiniciado con WatchdogSec habilitado.${NC}"
	fi

	# 6. Detect and disable legacy neon-link services
	for LEGACY_SVC in redpill-neonlink.service; do
		if systemctl --user is-enabled "$LEGACY_SVC" &>/dev/null; then
			echo -e "${YELLOW}Deshabilitando servicio legacy: $LEGACY_SVC${NC}"
			systemctl --user stop "$LEGACY_SVC" 2>/dev/null || true
			systemctl --user disable "$LEGACY_SVC" 2>/dev/null || true
			echo -e "${GREEN}✓ $LEGACY_SVC deshabilitado.${NC}"
		fi
	done

	# 7. Verificación post-update (config <-> runtime) — doctor síncrono.
	# Cierra el hueco: hasta ahora el update aplicaba cambios pero nunca verificaba el resultado.
	echo -e "${BLUE}Verificando salud post-update (doctor)...${NC}"
	uv run python scripts/doctor.py || echo -e "${YELLOW}[doctor] reportó incidencias — revísalas arriba.${NC}"

	# 7.5 Refrescar el engrama PROTOCOL VERSION desde CHANGELOG (paso de release).
	uv run python -m red_pill.bunker_lifecycle || echo -e "${YELLOW}[lifecycle] no se pudo refrescar PROTOCOL VERSION.${NC}"
else
	echo -e "${RED}[ERROR] 'uv' no encontrado. Por favor, instala astral/uv para completar el upgrade.${NC}"
fi

echo -e "\n${GREEN}Upgrade Finalizado con éxito.${NC}"
echo -e "Por favor, ${YELLOW}reinicia tu Servidor MCP${NC} en el IDE para cargar los nuevos módulos v7.1.0."
echo -e "${BLUE}------------------------------------------------------------------${NC}"
