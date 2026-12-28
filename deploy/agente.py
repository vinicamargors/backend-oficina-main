#!/usr/bin/env python3
"""Agente do painel admin.mecanify.com.br. Roda no host da VM (autotec-agente.service), fora dos containers.

Só faz chamadas de SAÍDA: a cada 15 s manda as métricas ao Supabase e leva os pedidos do painel. Não escuta porta.
Um pedido só escolhe um item das listas abaixo; nada que vem de fora entra numa linha de comando.
Instalado e atualizado pelo atualizar.sh. Só biblioteca padrão. Logs: journalctl -u autotec-agente
"""
import json
import os
import re
import socket
import subprocess
import time
import urllib.request

ENV = "/etc/autotec/api.env"
INTERVALO = 15
CONTAINERS = ("api", "web", "whatsapp-bot", "cloudflared")
UNIDADES = {"deploy": "autotec-deploy", "backup": "autotec-backup", "agente": "autotec-agente"}


def rodar(*args, limite=20):
    """(deu certo, saída). Lista de argumentos, nunca shell."""
    try:
        r = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=limite)
        return r.returncode == 0, r.stdout.decode("utf-8", "replace").strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, type(e).__name__


def ler_env(caminho=ENV):
    v = {}
    with open(caminho, encoding="utf-8") as f:
        for linha in f:
            k, igual, valor = linha.strip().partition("=")
            if igual and not k.startswith("#"):
                v[k.strip()] = valor.strip().strip("'\"")
    return v


PADROES = [
    (re.compile(r"eyJ[\w-]{8,}\.[\w-]+\.[\w-]*"), "[token]"),
    (re.compile(r"(?i)(bearer\s+)\S+"), r"\1[token]"),
    (re.compile(r"\b(sb_secret_|sk_live_|sk_test_|whsec_|ghp_|github_pat_)[\w-]+"), r"\1[oculto]"),
    (re.compile(r"(://[^\s:/@]+:)\S+@"), r"\1[oculto]@"),
    (re.compile(r"(?i)((?:senha|password|passwd|secret|token|api_?key)[\"']?\s*[=:]\s*[\"']?)[^\s\"',&}]+"), r"\1[oculto]"),
]


def mascarar(texto, env):
    """Os logs saem da VM: tira todo valor do segredo do Vault e o que parecer token ou senha."""
    for k, valor in sorted(env.items(), key=lambda kv: -len(kv[1])):
        if len(valor) >= 8 and re.search(r"KEY|TOKEN|SECRET|SENHA|PASS|DB_URL|CREDENTIAL", k):
            texto = texto.replace(valor, "[oculto]")
    for padrao, troca in PADROES:
        texto = padrao.sub(troca, texto)
    return texto


# ---------- métricas ----------

def tempos_cpu():
    with open("/proc/stat") as f:
        n = [int(x) for x in f.readline().split()[1:9]]
    return sum(n), n[3] + n[4]  # total, parada (idle + iowait)


def memoria():
    with open("/proc/meminfo") as f:
        m = {linha.split(":")[0]: int(linha.split()[1]) * 1024 for linha in f}
    return m["MemTotal"], m["MemTotal"] - m["MemAvailable"]


def container_id(servico):
    ok, ids = rodar("docker", "ps", "-aq", "--filter", "label=com.docker.compose.project=autotec",
                    "--filter", f"label=com.docker.compose.service={servico}")
    return ids.split()[0] if ok and ids else None


def estado(cid):
    ok, s = rodar("docker", "inspect", "-f",
                  "{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}|{{.State.StartedAt}}|{{.RestartCount}}|{{.Image}}", cid)
    partes = s.split("|")
    return partes if ok and len(partes) == 5 else None


def containers():
    lista, por_id = [], {}
    for servico in CONTAINERS:
        cid = container_id(servico)
        e = cid and estado(cid)
        if not e:
            if servico != "whatsapp-bot":  # o bot só existe numa das VMs
                lista.append({"servico": servico, "estado": "ausente"})
            continue
        _, criada = rodar("docker", "image", "inspect", "-f", "{{.Created}}", e[4])
        item = {"servico": servico, "estado": e[0], "saude": e[1] or None, "desde": e[2], "reinicios": int(e[3]), "imagem_de": criada[:19] + "Z"}
        lista.append(item)
        if e[0] == "running":
            por_id[cid] = item
    if por_id:
        ok, s = rodar("docker", "stats", "--no-stream", "--format", "{{.ID}}|{{.CPUPerc}}|{{.MemUsage}}|{{.MemPerc}}", *por_id)
        for linha in s.splitlines() if ok else []:
            p = linha.split("|")
            if len(p) == 4 and p[0] in por_id:
                por_id[p[0]].update(cpu=p[1], ram=p[2].split("/")[0].strip(), ram_pct=p[3])
    return lista


def unidade(nome):
    ok, s = rodar("systemctl", "show", nome, "-p", "ActiveState,Result")
    v = dict(linha.split("=", 1) for linha in s.splitlines() if "=" in linha) if ok else {}
    return {"rodando": v.get("ActiveState") == "activating", "ok": v.get("Result") == "success"}


def ultimo_backup():
    """Hora (epoch) do último 'backup ok' no journal, que sobrevive a reinício da VM."""
    ok, s = rodar("journalctl", "-u", "autotec-backup", "--grep", "^backup ok", "-n", "1", "-o", "json", "--no-pager")
    try:
        return int(json.loads(s.splitlines()[-1])["__REALTIME_TIMESTAMP"]) // 1_000_000 if ok else None
    except (ValueError, KeyError, IndexError):
        return None


class Coletor:
    def __init__(self):
        self.cpu = tempos_cpu()
        self.lento, self.lento_em = {}, 0.0

    def coletar(self):
        antes, self.cpu = self.cpu, tempos_cpu()
        total = self.cpu[0] - antes[0]
        ram_total, ram_usada = memoria()
        d = os.statvfs("/")
        disco_total, disco_livre = d.f_blocks * d.f_frsize, d.f_bavail * d.f_frsize
        if time.monotonic() - self.lento_em > 60 or not self.lento:
            achou, commit = rodar("git", "-c", "safe.directory=/opt/autotec", "-C", "/opt/autotec", "rev-parse", "--short", "HEAD")
            self.lento = {"containers": containers(), "deploy": unidade("autotec-deploy"), "commit": commit[:12] if achou else "?",
                          "backup": {**unidade("autotec-backup"), "ultimo_ok": ultimo_backup()}}
            self.lento_em = time.monotonic()
        with open("/proc/uptime") as f:
            ligada = int(float(f.read().split()[0]))
        return {
            "cpu_pct": round(100 * (1 - (self.cpu[1] - antes[1]) / total), 1) if total else 0,
            "carga": [round(x, 2) for x in os.getloadavg()], "nucleos": os.cpu_count(),
            "ram_total": ram_total, "ram_usada": ram_usada, "ram_pct": round(100 * ram_usada / ram_total, 1),
            "disco_total": disco_total, "disco_livre": disco_livre, "disco_pct": round(100 * (1 - disco_livre / disco_total), 1),
            "ligada_s": ligada, **self.lento,
        }


# ---------- pedidos do painel ----------

def reiniciar(servico):
    cid = container_id(servico)
    if not cid:
        return False, "Este serviço não existe neste servidor."
    ok, s = rodar("docker", "restart", "-t", "20", cid, limite=60)
    if not ok:
        return False, f"O Docker recusou: {s[-500:]}"
    for _ in range(45):
        e = estado(cid)
        if e and e[0] == "running" and e[1] in ("", "healthy"):
            return True, "Reiniciado e respondendo."
        time.sleep(2)
    return False, "Reiniciou, mas não ficou saudável em 90 segundos. Veja os logs."


def iniciar_unidade(nome, texto):
    ok, s = rodar("systemctl", "start", "--no-block", nome)
    return ok, texto if ok else s[-500:]


def logs(alvo):
    if alvo in UNIDADES:
        return rodar("journalctl", "-u", UNIDADES[alvo], "-n", "200", "--no-pager", "-o", "short-iso")
    cid = container_id(alvo)
    return rodar("docker", "logs", "--tail", "200", "--timestamps", cid) if cid else (False, "Este serviço não existe neste servidor.")


def executar(pedido, env):
    acao, alvo = pedido.get("acao"), pedido.get("alvo")
    if acao == "reiniciar" and alvo in CONTAINERS:
        return reiniciar(alvo)
    if acao == "atualizar" and alvo is None:
        return iniciar_unidade("autotec-deploy.service", "Atualização iniciada.")
    if acao == "backup" and alvo is None:
        return iniciar_unidade("autotec-backup.service", "Backup iniciado.")
    if acao == "logs" and (alvo in CONTAINERS or alvo in UNIDADES):
        ok, s = logs(alvo)
        return ok, mascarar(s, env)[-60000:] or "Sem registros."
    return False, "Pedido fora da lista permitida."


def rpc(env, funcao, dados):
    chave = env["SUPABASE_SERVICE_KEY"]
    cab = {"apikey": chave, "content-type": "application/json"}
    if not chave.startswith("sb_"):
        cab["authorization"] = f"Bearer {chave}"
    req = urllib.request.Request(f"{env['SUPABASE_URL'].rstrip('/')}/rest/v1/rpc/{funcao}", json.dumps(dados).encode(), cab)
    with urllib.request.urlopen(req, timeout=15) as r:
        corpo = r.read()
    return json.loads(corpo) if corpo else None


def concluir(env, vm, pedido, ok, texto):
    for espera in (1, 3, 10, 0):
        try:
            return rpc(env, "admin_vm_concluir", {"p_vm": vm, "p_id": pedido["id"], "p_ok": ok, "p_resultado": texto.replace("\x00", "")})
        except Exception as e:  # noqa: BLE001 - reiniciar o cloudflared ou a rede pode falhar por instantes
            print(f"não consegui avisar o resultado: {type(e).__name__}", flush=True)
            time.sleep(espera)


def main():
    vm, coletor, falhas = socket.gethostname(), Coletor(), 0
    print(f"agente no ar em {vm}", flush=True)
    while True:
        try:
            env = ler_env()
            for pedido in rpc(env, "admin_vm_sincronizar", {"p_vm": vm, "p_dados": coletor.coletar()}) or []:
                print(f"pedido: {pedido.get('acao')} {pedido.get('alvo') or ''}", flush=True)
                try:
                    ok, texto = executar(pedido, env)
                except Exception as e:  # noqa: BLE001
                    ok, texto = False, f"Falhou no servidor: {type(e).__name__}"
                concluir(env, vm, pedido, ok, texto)
                coletor.lento_em = 0.0  # o painel vê o estado novo já no próximo envio
            falhas = 0
        except Exception as e:  # noqa: BLE001 - o agente nunca morre por falha de rede
            falhas += 1
            if falhas in (1, 20) or falhas % 240 == 0:
                print(f"sem contato com o Supabase ({falhas}x): {type(e).__name__}: {str(e)[:200]}", flush=True)
        time.sleep(INTERVALO)


if __name__ == "__main__":
    main()
