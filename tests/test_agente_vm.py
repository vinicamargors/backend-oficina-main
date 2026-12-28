"""Agente das VMs: só a lista fechada vira ação, log sai sem segredo e o deploy não depende dele."""
import importlib.util
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).parent.parent / "deploy"
spec = importlib.util.spec_from_file_location("agente", DEPLOY / "agente.py")
agente = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agente)


@pytest.fixture
def chamadas(monkeypatch):
    feitas = []

    def rodar(*args, limite=20):
        feitas.append(args)
        if args[:2] == ("docker", "ps"):
            return True, "abc123"
        if args[:2] == ("docker", "inspect"):
            return True, "running|healthy|2026-01-01T00:00:00Z|0|sha256:x"
        return True, "linha com SUPER-SEGREDO-1 e Bearer abc.def"

    monkeypatch.setattr(agente, "rodar", rodar)
    monkeypatch.setattr(agente.time, "sleep", lambda s: None)
    return feitas


@pytest.mark.parametrize("pedido", [
    {"acao": "shell", "alvo": "id"}, {"acao": "reiniciar", "alvo": "api; rm -rf /"}, {"acao": "reiniciar", "alvo": "postgres"},
    {"acao": "reiniciar", "alvo": None}, {"acao": "logs", "alvo": "../../etc/shadow"}, {"acao": "logs", "alvo": "ssh"},
    {"acao": "backup", "alvo": "api"}, {"acao": "atualizar", "alvo": "--help"}, {},
])
def test_fora_da_lista_nao_roda_nada(chamadas, pedido):
    ok, _ = agente.executar(pedido, {})
    assert not ok and chamadas == []


def test_reiniciar_usa_so_o_container_do_projeto(chamadas):
    assert agente.executar({"acao": "reiniciar", "alvo": "api"}, {}) == (True, "Reiniciado e respondendo.")
    assert "label=com.docker.compose.project=autotec" in chamadas[0]
    assert chamadas[1] == ("docker", "restart", "-t", "20", "abc123")


def test_reinicio_que_nao_fica_saudavel_e_falha(chamadas, monkeypatch):
    monkeypatch.setattr(agente, "estado", lambda c: ["running", "unhealthy", "", "0", ""])
    ok, texto = agente.executar({"acao": "reiniciar", "alvo": "api"}, {})
    assert not ok and "saudável" in texto


def test_log_sai_sem_segredo(chamadas):
    ok, texto = agente.executar({"acao": "logs", "alvo": "api"}, {"BOT_API_KEY": "SUPER-SEGREDO-1"})
    assert ok and texto == "linha com [oculto] e Bearer [token]"


@pytest.mark.parametrize("linha,sumiu", [
    ("postgresql://postgres.x:S3nh@forte@host:5432/db", "forte"), ('{"senha": "abc12345"}', "abc12345"),
    ("apikey=sb_secret_AbCdEf123", "AbCdEf123"), ("tok eyJhbGciOiJI.eyJzdWIi.c2ln fim", "eyJzdWIi"),
])
def test_mascara_por_padrao(linha, sumiu):
    assert sumiu not in agente.mascarar(linha, {})


def test_metricas_de_verdade_do_linux(chamadas):
    d = agente.Coletor().coletar()
    assert 0 <= d["cpu_pct"] <= 100 and 0 < d["ram_pct"] < 100 and 0 <= d["disco_pct"] <= 100
    assert [c["servico"] for c in d["containers"]] == list(agente.CONTAINERS)


def test_env_com_igual_no_valor_e_comentario(tmp_path):
    a = tmp_path / "e"
    a.write_text("# nota=1\nA=b=c==\n\nB='x y'\n", encoding="utf-8")
    assert agente.ler_env(a) == {"A": "b=c==", "B": "x y"}


def test_falha_do_agente_nao_derruba_o_deploy(tmp_path):
    """Roda a função real do atualizar.sh, com set -e, num lugar onde o systemctl falha."""
    texto = (DEPLOY / "atualizar.sh").read_text(encoding="utf-8")
    trecho = texto[texto.index("instalar_agente() {"):texto.index("# 3) e 4) imagens")]
    prova = 'set -euo pipefail\ninstall() { return 1; }\nsystemctl() { return 1; }\n' + trecho + "\necho SEGUIU\n"
    r = subprocess.run(["bash", "-c", prova], capture_output=True, text=True)
    assert r.returncode == 0 and "AVISO" in r.stdout and r.stdout.strip().endswith("SEGUIU")


def test_agente_nao_abre_porta_nem_usa_shell():
    fonte = (DEPLOY / "agente.py").read_text(encoding="utf-8")
    assert "shell=True" not in fonte and "os.system" not in fonte and ".listen(" not in fonte and "HTTPServer" not in fonte
    assert b"\r" not in (DEPLOY / "agente.py").read_bytes()
