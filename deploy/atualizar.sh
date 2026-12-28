#!/usr/bin/env bash
# Roda a cada ~2 min por autotec-deploy.timer (e uma vez no boot). Idempotente: sem versão nova, não reinicia nada.
# Passos: 1) lê o segredo do Vault  2) atualiza o repositório de deploy  3) puxa imagens  4) sobe com rollback automático se falhar.
set -euo pipefail

source /etc/autotec/vm.conf      # SECRET_OCID, REPO_URL, GIT_BRANCH (escrito pelo cloud-init)
export COMPOSE_PROFILES        # opcional, por VM: 'bot' liga o container do WhatsApp só nesta VM (ver RUNBOOK, Bot WhatsApp)
umask 077

# 1) Vault -> /etc/autotec/api.env (formato KEY=VALUE, um por linha). Rotacionar segredo = editar no Vault.
tmp="$(mktemp /etc/autotec/.api.env.XXXXXX)"
/opt/oci/bin/oci secrets secret-bundle get --secret-id "$SECRET_OCID" --auth instance_principal \
  --query 'data."secret-bundle-content".content' --raw-output | base64 -d > "$tmp"
mv "$tmp" /etc/autotec/api.env

# 1b) Separa segredos por container (menor privilegio)
grep -E '^(TUNNEL_TOKEN)=' /etc/autotec/api.env > /etc/autotec/cloudflared.env || true
grep -Ev '^(TUNNEL_TOKEN|BACKUP_DB_URL|BACKUP_BUCKET|BACKUP_DRIVE_REMOTE|RCLONE_CONFIG|GIT_READ_TOKEN|GHCR_READ_TOKEN)=' /etc/autotec/api.env > /etc/autotec/api-runtime.env || true

# shellcheck disable=SC1091
set -a; source /etc/autotec/api.env; set +a

# 2) compose e este script vêm do repositório. GIT_READ_TOKEN (só leitura) é opcional e nunca vai para URL/.git/config.
ORIGEM="https://${REPO_URL}"
askpass="$(mktemp /tmp/.git-askpass.XXXXXX)"
trap 'rm -f "$askpass"' EXIT
chmod 700 "$askpass"
printf '#!/bin/sh\necho "${GIT_READ_TOKEN:-}"\n' > "$askpass"
export GIT_ASKPASS="$askpass" GIT_TERMINAL_PROMPT=0
if [ ! -d /opt/autotec/.git ]; then
  git clone --branch "$GIT_BRANCH" "$ORIGEM" /opt/autotec
fi
git -C /opt/autotec remote set-url origin "$ORIGEM"
git -C /opt/autotec fetch --quiet origin "$GIT_BRANCH"
git -C /opt/autotec reset --quiet --hard "origin/$GIT_BRANCH"

# Backup diario: VM antiga não tem as unidades (o cloud-init só roda no 1º boot), então instala daqui. Idempotente.
chmod +x /opt/autotec/deploy/*.sh
install -m 0644 /opt/autotec/deploy/systemd/autotec-backup.service /opt/autotec/deploy/systemd/autotec-backup.timer \
  /opt/autotec/deploy/systemd/autotec-backup-falhou.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now autotec-backup.timer >/dev/null 2>&1

# Agente do painel admin (deploy/agente.py). Só reinicia quando muda, e uma falha aqui nunca impede o deploy.
instalar_agente() {
  local origem=/opt/autotec/deploy/agente.py destino=/usr/local/lib/autotec/agente.py
  local unidade=/opt/autotec/deploy/systemd/autotec-agente.service instalada=/etc/systemd/system/autotec-agente.service
  if cmp -s "$origem" "$destino" && cmp -s "$unidade" "$instalada" && systemctl is-active --quiet autotec-agente; then return 0; fi
  install -D -m 0755 "$origem" "$destino" && install -m 0644 "$unidade" "$instalada" && systemctl daemon-reload \
    && systemctl enable autotec-agente >/dev/null 2>&1 && systemctl restart autotec-agente
}
instalar_agente || echo "AVISO: o agente do painel admin nao foi instalado; o deploy continua."

# 3) e 4) imagens. API_TAG / WEB_TAG (no segredo) fixam uma versão para rollback; sem elas, segue a main.
# GHCR_READ_TOKEN também é opcional: imagens públicas no GHCR são baixadas sem login.
if [ -n "${GHCR_READ_TOKEN:-}" ]; then
  echo "$GHCR_READ_TOKEN" | docker login ghcr.io -u "$GHCR_USER" --password-stdin >/dev/null
fi

cd /opt/autotec/deploy
API_IMG="ghcr.io/vinicamargors/backend-oficina-main:${API_TAG:-main}"
WEB_IMG="ghcr.io/vinicamargors/frontend-oficina-main:${WEB_TAG:-main}"
FAILED_FILE="/etc/autotec/.failed-deploy-ids"

PREV_API_ID="$(docker compose ps -q api 2>/dev/null | xargs -r docker inspect -f '{{.Image}}' 2>/dev/null || true)"
PREV_WEB_ID="$(docker compose ps -q web 2>/dev/null | xargs -r docker inspect -f '{{.Image}}' 2>/dev/null || true)"

docker compose pull --quiet

NEW_API_ID="$(docker image inspect -f '{{.Id}}' "$API_IMG" 2>/dev/null || true)"
NEW_WEB_ID="$(docker image inspect -f '{{.Id}}' "$WEB_IMG" 2>/dev/null || true)"
# O segredo entra na conta: se a falha foi uma chave errada, corrigir no Vault tem que fazer tentar de novo com a mesma imagem.
NEW_PAIR="${NEW_API_ID}:${NEW_WEB_ID}:$(sha256sum < /etc/autotec/api.env | cut -c1-16)"

if [ -f "$FAILED_FILE" ] && [ "$(cat "$FAILED_FILE")" = "$NEW_PAIR" ] && [ -n "$PREV_API_ID" ]; then
  echo "AVISO: imagem $NEW_PAIR falhou anteriormente; mantendo versão saudável ($PREV_API_ID) até novo push no GHCR."
  docker tag "$PREV_API_ID" "$API_IMG" 2>/dev/null || true
  [ -n "$PREV_WEB_ID" ] && docker tag "$PREV_WEB_ID" "$WEB_IMG" 2>/dev/null || true
  exit 0
fi

if ! docker compose up -d --remove-orphans; then
  echo "ERRO: nova imagem falhou ao subir/passar no healthcheck; revertendo para versão anterior..."
  printf '%s' "$NEW_PAIR" > "$FAILED_FILE"
  if [ -n "$PREV_API_ID" ]; then
    docker tag "$PREV_API_ID" "$API_IMG" 2>/dev/null || true
  fi
  if [ -n "$PREV_WEB_ID" ]; then
    docker tag "$PREV_WEB_ID" "$WEB_IMG" 2>/dev/null || true
  fi
  docker compose up -d --remove-orphans || true
  exit 1
fi

rm -f "$FAILED_FILE"
docker image prune -f >/dev/null
