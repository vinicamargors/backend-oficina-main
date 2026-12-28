import hmac
import logging
import os
import re
import httpx
from fastapi import HTTPException, Security, Header, Depends, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from supabase_auth.errors import AuthError
from core.database import supabase

_log = logging.getLogger("uvicorn.error")
seguranca_armada = HTTPBearer()

def limpar_telefone(tel: str) -> str:
    """Remove caracteres não numéricos do telefone."""
    return re.sub(r"\D", "", tel) if tel else ""

def validar_token(credentials: HTTPAuthorizationCredentials = Security(seguranca_armada)):
    """Valida o JWT no Supabase Auth e devolve o usuário do Auth (sem exigir perfil)."""
    rejeitado = HTTPException(
        status_code=401,
        detail="Passaporte rejeitado pela matriz. Token inválido, expirado ou corrompido."
    )
    try:
        resposta = supabase.auth.get_user(credentials.credentials)
    except AuthError as e:
        # "Invalid API key" = a chave do SERVIDOR (SUPABASE_SERVICE_KEY) está errada, não o token do usuário.
        # Se virasse 401, a tela deslogaria todo mundo sem ninguém saber o motivo.
        if "api key" in str(e).lower():
            _log.error("SUPABASE_SERVICE_KEY/SUPABASE_URL rejeitados pelo Supabase Auth (%s). Confira as variáveis do servidor.", e)
            raise HTTPException(status_code=503, detail="Configuração do servidor inválida (chave do banco). Avise o suporte.")
        raise rejeitado  # o Auth respondeu que o token não vale
    except httpx.HTTPError:  # falha de conexão não é culpa do token: a tela repete a chamada
        raise HTTPException(status_code=503, detail="Serviço de autenticação indisponível. Tente novamente.")
    except Exception:
        _log.exception("Erro inesperado ao validar o token")  # antes virava 401 mudo
        raise rejeitado
    if not resposta or not resposta.user:
        raise rejeitado
    return resposta.user

def validar_passaporte(request: Request, auth_user=Depends(validar_token)):
    """
    Busca o perfil real e ativo na tabela usuarios e garante que o empresa_id
    pedido na URL/query é o da empresa do usuário (master acessa todas).
    """
    perfil = supabase.table("usuarios").select("*").eq("id", auth_user.id).execute().data
    if not perfil or not perfil[0].get("ativo"):
        raise HTTPException(status_code=403, detail="Usuário inativo ou sem perfil vinculado.")

    usuario = perfil[0]
    usuario.pop("senha_hash", None)
    usuario["sub"] = auth_user.id  # retrocompatibilidade até ajuste de /me

    if usuario.get("cargo") != "master":
        empresa = supabase.table("empresas").select("ativo, onboarding_pendente").eq("id", str(usuario.get("empresa_id"))).execute().data
        if not empresa or not empresa[0].get("ativo"):
            raise HTTPException(status_code=403, detail="Empresa inativa ou suspensa.")
        usuario["onboarding_pendente"] = bool(empresa[0].get("onboarding_pendente"))

    empresa_pedida = request.path_params.get("empresa_id") or request.query_params.get("empresa_id")
    if (
        empresa_pedida
        and usuario.get("cargo") != "master"
        and str(empresa_pedida) != str(usuario.get("empresa_id"))
    ):
        raise HTTPException(status_code=403, detail="Acesso negado a dados de outra empresa.")
    return usuario

def empresa_do_usuario(usuario: dict, empresa_informada) -> str:
    """Para payloads com empresa_id: master escolhe; os demais sempre gravam na própria empresa."""
    if usuario.get("cargo") == "master" and empresa_informada:
        return str(empresa_informada)
    return str(usuario["empresa_id"])

def garantir_da_empresa(tabela: str, registro_id, empresa_id: str, nome: str) -> None:
    """404 se o registro (cliente, veículo, OS, usuário...) não pertence à empresa. None é ignorado."""
    if registro_id is None:
        return
    achou = supabase.table(tabela).select("id").eq("id", str(registro_id)).eq("empresa_id", str(empresa_id)).execute().data
    if not achou:
        raise HTTPException(status_code=404, detail=f"{nome} não encontrado nesta empresa.")

def exigir_cargos(*cargos_permitidos: str):
    def dependency(usuario: dict = Depends(validar_passaporte)):
        if usuario.get("cargo") not in cargos_permitidos:
            raise HTTPException(status_code=403, detail="Acesso negado para o seu perfil.")
        return usuario
    return dependency

def validar_chave_bot(x_bot_key: str = Header(...)):
    bot_key = os.getenv("BOT_API_KEY")
    if not bot_key or not hmac.compare_digest(x_bot_key, bot_key):
        raise HTTPException(status_code=403, detail="Acesso não autorizado ao módulo do Bot.")


async def ler_body_limitado(request: Request, max_bytes: int = 1_048_576) -> bytes:
    """Lê o corpo da requisição em chunks respeitando um limite máximo de bytes."""
    cl = request.headers.get("content-length")
    if cl and cl.isdigit() and int(cl) > max_bytes:
        raise HTTPException(status_code=413, detail="Payload excede o tamanho máximo permitido.")
    buf = bytearray()
    async for chunk in request.stream():
        buf.extend(chunk)
        if len(buf) > max_bytes:
            raise HTTPException(status_code=413, detail="Payload excede o tamanho máximo permitido.")
    return bytes(buf)


async def ler_upload_limitado(arquivo, max_bytes: int = 5 * 1024 * 1024) -> bytes:
    """Lê UploadFile em chunks respeitando um limite máximo de bytes."""
    buf = bytearray()
    while True:
        chunk = await arquivo.read(65536)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > max_bytes:
            raise HTTPException(status_code=413, detail="Arquivo excede o tamanho máximo permitido.")
    return bytes(buf)


PERFIS_EQUIPE = ("SUPER_ADMIN", "FINANCEIRO", "SUPORTE", "COMERCIAL")


def exigir_equipe(*perfis: str):
    """Equipe interna do Mecanify (tabela admin_equipe). SUPER_ADMIN passa sempre; o cargo `master` equivale a ele."""
    def dependency(auth_user=Depends(validar_token)):
        linhas = supabase.table("admin_equipe").select("email, perfil, ativo").eq("user_id", auth_user.id).execute().data
        if linhas:  # está na equipe: vale só o que a equipe diz (membro desativado não volta pelo cargo master)
            membro = linhas[0]
            perfil = membro["perfil"] if membro.get("ativo") else None
            email = membro["email"]
        else:
            usuario = supabase.table("usuarios").select("email, cargo, ativo").eq("id", auth_user.id).execute().data
            master = bool(usuario) and usuario[0].get("ativo") and usuario[0].get("cargo") == "master"
            perfil, email = ("SUPER_ADMIN", usuario[0].get("email")) if master else (None, None)
        if perfil is None or (perfil != "SUPER_ADMIN" and perfil not in perfis):
            raise HTTPException(status_code=403, detail="Acesso negado para o seu perfil.")
        return {"id": str(auth_user.id), "email": email or "", "perfil": perfil}
    return dependency
