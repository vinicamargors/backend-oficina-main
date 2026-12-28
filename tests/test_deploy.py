"""Fase 4.1 — o que a imagem de produção precisa: /health sem banco e CORS fechado pela variável ALLOWED_ORIGINS."""
import importlib
import os

import pytest
from fastapi.testclient import TestClient

import main

ORIGEM = "https://app.mecanify.com.br"


def _preflight(client, origem):
    h = {"Origin": origem, "Access-Control-Request-Method": "GET"}
    return client.options("/api/v1/health", headers=h).headers.get("access-control-allow-origin")


@pytest.mark.cenario("F41-H", "GET /api/v1/health responde 200 sem token e sem tocar o banco")
def test_health():
    r = TestClient(main.app).get("/api/v1/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


@pytest.mark.cenario("F41-C", "Com ALLOWED_ORIGINS só as origens configuradas passam; sem a variável, fecha no domínio padrão do app")
def test_cors_por_variavel(monkeypatch):
    try:
        extra = "https://preview.mecanify.com.br"
        monkeypatch.setenv("ALLOWED_ORIGINS", f"{ORIGEM},{extra}")
        configurado = TestClient(importlib.reload(main).app)
        assert _preflight(configurado, ORIGEM) == ORIGEM
        assert _preflight(configurado, extra) == extra
        assert _preflight(configurado, "https://evil.example") is None
        monkeypatch.delenv("ALLOWED_ORIGINS")
        padrao = TestClient(importlib.reload(main).app)
        assert _preflight(padrao, ORIGEM) == ORIGEM
        assert _preflight(padrao, "https://qualquer.example") is None
    finally:
        monkeypatch.undo()
        importlib.reload(main)


@pytest.mark.cenario("F41-K", "Chave do Supabase do SERVIDOR inválida (config errada) → 503 e log claro, não 401 'token inválido' que desloga todo mundo")
def test_chave_do_servidor_invalida_nao_vira_token_invalido(monkeypatch):
    from types import SimpleNamespace
    from supabase_auth.errors import AuthApiError
    import core.security as security

    def get_user(_):
        raise AuthApiError("Invalid API key", 401, None)  # o que o Supabase responde a uma service_role errada

    monkeypatch.setattr(security, "supabase", SimpleNamespace(auth=SimpleNamespace(get_user=get_user)))
    r = TestClient(main.app).get("/api/v1/usuarios/me", headers={"Authorization": "Bearer qualquer"})
    assert r.status_code == 503 and "servidor" in r.json()["detail"].lower()

    def get_user_token_ruim(_):
        raise AuthApiError("invalid JWT: unable to parse", 403, "bad_jwt")  # token do usuário inválido de verdade

    monkeypatch.setattr(security, "supabase", SimpleNamespace(auth=SimpleNamespace(get_user=get_user_token_ruim)))
    assert TestClient(main.app).get("/api/v1/usuarios/me", headers={"Authorization": "Bearer qualquer"}).status_code == 401


@pytest.mark.cenario("F41-A", "deploy/cloud-init.yaml é ASCII puro: acento colado no console da Oracle vira byte Latin-1 e o cloud-init descarta o arquivo inteiro")
def test_cloud_init_so_ascii():
    from pathlib import Path
    texto = (Path(main.__file__).parent / "deploy" / "cloud-init.yaml").read_bytes()
    fora = [(i, b) for i, b in enumerate(texto) if b > 127]
    assert not fora, f"{len(fora)} bytes fora do ASCII (primeiro na posição {fora[0][0]})"


@pytest.mark.cenario("F41-G", "Sem GEMINI_API_KEY a API sobe; antes o processo inteiro morria no import")
def test_api_sobe_sem_chave_do_gemini():
    import subprocess
    import sys
    from pathlib import Path
    env = {k: v for k, v in os.environ.items() if k != "GEMINI_API_KEY"}
    env.update(SUPABASE_URL="http://localhost", SUPABASE_SERVICE_KEY="x", PYTHONIOENCODING="utf-8")
    codigo = "import dotenv; dotenv.load_dotenv = lambda *a, **k: False; import main"
    r = subprocess.run([sys.executable, "-c", codigo], cwd=Path(main.__file__).parent, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-400:]


@pytest.mark.cenario("F42-6", "Scripts de backup/restauração são sintaxe bash válida, sem CRLF (quebra no Linux) e sem segredo escrito")
def test_scripts_de_backup():
    import re
    import shutil
    import subprocess
    from pathlib import Path
    deploy = Path(main.__file__).parent / "deploy"
    arquivos = [deploy / "backup.sh", deploy / "restaurar-teste.sh", deploy / "atualizar.sh",
                deploy / "systemd" / "autotec-backup.service", deploy / "systemd" / "autotec-backup.timer"]
    for a in arquivos:
        texto = a.read_bytes()
        assert b"\r" not in texto, f"{a.name} com CRLF"
        assert not re.search(rb"postgresql://[^\s$]+:[^\s$@]+@", texto), f"{a.name} parece ter senha de banco escrita"
    if shutil.which("bash"):
        for sh in arquivos[:3]:
            r = subprocess.run(["bash", "-n", str(sh)], capture_output=True, text=True)
            assert r.returncode == 0, f"{sh.name}: {r.stderr}"


def test_dockerfile_copia_pasta_services_e_atualizar_tem_rollback():
    from pathlib import Path
    raiz = Path(main.__file__).parent
    dockerfile = (raiz / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY services services" in dockerfile
    assert "COPY core core" in dockerfile
    assert "COPY modules modules" in dockerfile

    atualizar = (raiz / "deploy" / "atualizar.sh").read_text(encoding="utf-8")
    assert "PREV_API_ID" in atualizar
    assert ".failed-deploy-ids" in atualizar
    assert "docker tag" in atualizar


def test_corrigir_segredo_tenta_de_novo_a_mesma_imagem(tmp_path):
    """Chave errada no Vault marca a versão como falha; a marca precisa mudar quando o segredo é corrigido."""
    import subprocess
    from pathlib import Path
    texto = (Path(main.__file__).parent / "deploy" / "atualizar.sh").read_text(encoding="utf-8")
    linha = next(l for l in texto.splitlines() if l.startswith("NEW_PAIR=")).replace("/etc/autotec/api.env", "./api.env")

    def marca(conteudo):
        (tmp_path / "api.env").write_text(conteudo)
        return subprocess.run(["bash", "-euc", f"NEW_API_ID=a NEW_WEB_ID=b; {linha}; echo $NEW_PAIR"], cwd=tmp_path, capture_output=True, text=True, check=True).stdout

    assert marca("K=errada") == marca("K=errada") != marca("K=certa")
