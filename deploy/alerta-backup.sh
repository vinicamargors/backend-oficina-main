#!/usr/bin/env bash
# Chamado pelo systemd quando o autotec-backup.service falha (OnFailure). Publica no topico "mecanify-alertas"
# do OCI Notifications, que manda e-mail para quem estiver inscrito.
set -euo pipefail

meta="$(curl -fsS -H 'Authorization: Bearer Oracle' http://169.254.169.254/opc/v2/instance/)"
compartimento="$(printf '%s' "$meta" | python3 -c 'import json,sys; print(json.load(sys.stdin)["compartmentId"])')"
topico="$(/opt/oci/bin/oci ons topic list --auth instance_principal -c "$compartimento" --name mecanify-alertas \
  --query 'data[0]."topic-id"' --raw-output)"
[ -n "$topico" ] || { echo "topico mecanify-alertas nao encontrado" >&2; exit 1; }

log="$(journalctl -u autotec-backup -n 20 --no-pager -o cat 2>&1 | tail -c 3000)"
/opt/oci/bin/oci ons message publish --auth instance_principal --topic-id "$topico" \
  --title "Mecanify: backup do banco FALHOU em $(hostname) ($(date -u +%F))" \
  --body "O backup diario falhou. Ultimas linhas do log:

$log

Para ver tudo: journalctl -u autotec-backup -n 50 (na VM, pelo Bastion)." >/dev/null
echo "alerta enviado"
