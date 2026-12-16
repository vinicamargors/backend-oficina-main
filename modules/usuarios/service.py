import logging
from typing import Optional
from fastapi import HTTPException
from core.errors import erro_auth
from core.database import supabase, supabase_admin
from core.security import limpar_telefone
from core.assinaturas import gravar_plano, exigir_limite_funcionarios
from modules.agenda.service import obter_config
from .schemas import UsuarioCreate, UsuarioUpdate

_erro_auth = erro_auth
PAGINA_AUTH, MAX_PAGINAS_AUTH = 200, 50  # a API de admin do Auth não filtra por e-mail: lê página a página e para no achado


def _achar_auth_por_email(email: str):
    """Login do Auth com este e-mail, sem baixar a lista inteira de uma vez (para ao achar; no máximo 10 mil logins)."""
    for pagina in range(1, MAX_PAGINAS_AUTH + 1):
        lote = supabase_admin.auth.admin.list_users(page=pagina, per_page=PAGINA_AUTH)
        achou = next((u for u in lote if (getattr(u, "email", "") or "").lower() == email), None)
        if achou or len(lote) < PAGINA_AUTH:
            return achou
    return None


def listar_usuarios(empresa_id: str):
    return supabase.table("usuarios").select("*").eq("empresa_id", empresa_id).order("nome").execute().data

COLUNAS_EQUIPE = "id, nome, email, telefone, cargo, ativo, bate_ponto, empresa_id, estrelas_media, total_avaliacoes"

def listar_equipe(empresa_id: str):
    return supabase.table("usuarios").select(COLUNAS_EQUIPE).eq("empresa_id", empresa_id).order("nome").execute().data

def _garantir_telefone_unico(tel_limpo: Optional[str], empresa_id: str, usuario_id: Optional[str] = None) -> None:
    """Único dentro da oficina; o mesmo número pode existir em outra (o bot trata a ambiguidade)."""
    if not tel_limpo:
        return
    existentes = supabase.table("usuarios").select("id").eq("empresa_id", str(empresa_id)).eq("telefone", tel_limpo).execute().data or []
    if any(str(r.get("id")) != str(usuario_id or "") for r in existentes):
        raise HTTPException(status_code=409, detail="Este telefone já está cadastrado para outro usuário da sua oficina.")


def criar_usuario(dados: UsuarioCreate, empresa_id: str):
    if dados.ativo:
        exigir_limite_funcionarios(empresa_id)
    tel_limpo = limpar_telefone(dados.telefone) or None
    _garantir_telefone_unico(tel_limpo, empresa_id)
    try:
        user_auth = supabase_admin.auth.admin.create_user({
            "email": dados.email,
            "password": dados.senha,
            "email_confirm": True
        })
    except Exception as e:
        raise HTTPException(status_code=400, detail=_erro_auth(e, "Não foi possível criar o acesso deste usuário."))

    db_data = {
        "id": user_auth.user.id,
        "nome": dados.nome,
        "email": dados.email,
        "telefone": tel_limpo,
        "cargo": dados.cargo,
        "ativo": dados.ativo,
        "empresa_id": empresa_id,
        "salario_base": dados.salario_base if dados.salario_base is not None else 0.0,
        "comissao_servico_pct": dados.comissao_servico_pct if dados.comissao_servico_pct is not None else 0.0,
        "comissao_peca_pct": dados.comissao_peca_pct if dados.comissao_peca_pct is not None else 0.0,
        "vale_transporte": dados.vale_transporte if dados.vale_transporte is not None else 0.0,
        "vale_refeicao": dados.vale_refeicao if dados.vale_refeicao is not None else 0.0,
        "paga_hora_extra": dados.paga_hora_extra if dados.paga_hora_extra is not None else False,
        "valor_hora_extra": dados.valor_hora_extra if dados.valor_hora_extra is not None else 0.0,
        "bate_ponto": dados.bate_ponto if dados.bate_ponto is not None else (dados.cargo not in ("DONO", "master")),
        "estrelas_media": dados.estrelas_media,
        "total_avaliacoes": dados.total_avaliacoes if dados.total_avaliacoes is not None else 0,
    }
    response = supabase.table("usuarios").insert(db_data).execute()
    return response.data[0]

def _bloquear_alvo_master(alvo: dict, cargo_chamador: Optional[str]) -> None:
    if alvo.get("cargo") == "master" and cargo_chamador != "master":
        raise HTTPException(status_code=403, detail="Apenas usuários master podem gerenciar contas master.")


def atualizar_usuario(usuario_id: str, empresa_id: str, dados: UsuarioUpdate, cargo_chamador: Optional[str] = None):
    existente = supabase.table("usuarios").select("*").eq("id", usuario_id).eq("empresa_id", empresa_id).execute().data
    if not existente:
        raise HTTPException(status_code=404, detail="Funcionário não encontrado.")
    _bloquear_alvo_master(existente[0], cargo_chamador)

    email_cadastrado = (existente[0].get("email") or "").strip().lower()

    if dados.senha:
        senha_sincronizada = False
        # 1. Tenta atualizar direto pelo usuario_id no Supabase Auth
        try:
            supabase_admin.auth.admin.update_user_by_id(usuario_id, {"password": dados.senha})
            senha_sincronizada = True
        except Exception:
            pass

        # 2. Se não encontrou pelo ID (ex: usuário criado no banco sem ID correspondente no Auth), busca apenas pelo email já cadastrado
        if not senha_sincronizada and email_cadastrado:
            try:
                target_user = _achar_auth_por_email(email_cadastrado)
                if target_user:
                    if str(target_user.id) != str(usuario_id):
                        outro = supabase.table("usuarios").select("id").eq("id", str(target_user.id)).execute().data or []
                        if any(str(r.get("id")) != str(usuario_id) for r in outro):
                            raise HTTPException(status_code=400, detail="Não foi possível sincronizar a senha com este usuário.")
                    supabase_admin.auth.admin.update_user_by_id(target_user.id, {"password": dados.senha})
                    senha_sincronizada = True
                else:
                    # 3. Se o funcionário não existia no Supabase Auth, cria o acesso dele agora com a nova senha!
                    supabase_admin.auth.admin.create_user({
                        "id": usuario_id,
                        "email": email_cadastrado,
                        "password": dados.senha,
                        "email_confirm": True
                    })
                    senha_sincronizada = True
            except HTTPException:
                raise
            except Exception as e:
                raise HTTPException(status_code=400, detail=_erro_auth(e, "Não foi possível trocar a senha agora."))

        if not senha_sincronizada:
            raise HTTPException(status_code=400, detail="Não foi possível sincronizar a senha com o provedor de autenticação.")

    # Só altera email no Auth se o usuário realmente forneceu um email diferente do atual
    email_mudou = False
    if dados.email:
        email_atual = (existente[0].get("email") or "").strip().lower()
        novo_email = dados.email.strip().lower()
        if novo_email != email_atual:
            email_mudou = True
            try:
                supabase_admin.auth.admin.update_user_by_id(usuario_id, {"email": dados.email, "email_confirm": True})
            except Exception:
                raise HTTPException(status_code=400, detail="Este e-mail já está sendo usado por outro usuário global.")

    campos = dados.model_dump(exclude={"senha"}, exclude_unset=True, mode='json')
    if not email_mudou and "email" in campos:
        campos.pop("email", None)

    if "telefone" in campos and campos["telefone"] is not None:
        tel_limpo = limpar_telefone(campos["telefone"]) or None
        _garantir_telefone_unico(tel_limpo, empresa_id, usuario_id)
        campos["telefone"] = tel_limpo

    if not campos:
        return existente[0]

    if campos.get("ativo") is True and not existente[0].get("ativo"):
        exigir_limite_funcionarios(empresa_id)

    response = supabase.table("usuarios").update(campos).eq("id", usuario_id).eq("empresa_id", empresa_id).execute()
    if not response.data:
        raise HTTPException(status_code=404, detail="Funcionário não encontrado.")
    return response.data[0]

def desativar_usuario(usuario_id: str, empresa_id: str, cargo_chamador: Optional[str] = None):
    existente = supabase.table("usuarios").select("id, cargo").eq("id", usuario_id).eq("empresa_id", empresa_id).execute().data
    if not existente:
        raise HTTPException(status_code=404, detail="Funcionário não encontrado.")
    _bloquear_alvo_master(existente[0], cargo_chamador)
    response = supabase.table("usuarios").update({"ativo": False}).eq("id", usuario_id).eq("empresa_id", empresa_id).execute()
    if not response.data:
        raise HTTPException(status_code=404, detail="Funcionário não encontrado.")
    return {"status": "sucesso", "detail": "Funcionário desativado com sucesso (exclusão lógica)."}

def reativar_usuario(usuario_id: str, empresa_id: str, cargo_chamador: Optional[str] = None):
    existente = supabase.table("usuarios").select("id, ativo, cargo").eq("id", usuario_id).eq("empresa_id", empresa_id).execute().data
    if not existente:
        raise HTTPException(status_code=404, detail="Funcionário não encontrado.")
    _bloquear_alvo_master(existente[0], cargo_chamador)
    if not existente[0].get("ativo"):
        exigir_limite_funcionarios(empresa_id)
    supabase.table("usuarios").update({"ativo": True}).eq("id", usuario_id).eq("empresa_id", empresa_id).execute()
    return {"status": "sucesso", "detail": "Funcionário reativado com sucesso."}


def onboarding_oficina(auth_user):
    """Cria oficina + configuração + perfil DONO para quem acabou de criar conta no Supabase Auth."""
    existente = supabase.table("usuarios").select("*").eq("id", auth_user.id).execute().data
    if existente:
        existente[0].pop("senha_hash", None)
        return existente[0]

    if auth_user.email and supabase.table("usuarios").select("id").eq("email", auth_user.email).execute().data:
        raise HTTPException(status_code=409, detail="Já existe um perfil com este e-mail. Contate o administrador da oficina.")

    meta = auth_user.user_metadata or {}
    nome = (meta.get("nome") or (auth_user.email or "").split("@")[0] or "Responsável").strip()
    nome_oficina = (meta.get("nome_fantasia") or f"Oficina {nome}").strip()
    telefone = limpar_telefone(meta.get("telefone")) or None

    empresa = supabase.table("empresas").insert({
        "nome_fantasia": nome_oficina, "email": auth_user.email, "telefone": telefone,
        "ativo": True, "onboarding_pendente": True,
    }).execute().data[0]
    try:
        gravar_plano(empresa["id"])
        obter_config(empresa["id"])  # agenda com os padrões e o tipo "Atendimento" já na criação
        supabase.table("configuracoes_empresa").insert({
            "empresa_id": empresa["id"], "nome_exibicao": nome_oficina,
            "cor_primaria": "#1e3a8a", "cor_secundaria": "#f97316",
        }).execute()
        perfil = supabase.table("usuarios").insert({
            "id": auth_user.id, "nome": nome, "email": auth_user.email, "telefone": telefone,
            "cargo": "DONO", "ativo": True, "empresa_id": empresa["id"],
        }).execute().data[0]
    except Exception:
        supabase.table("configuracoes_empresa").delete().eq("empresa_id", empresa["id"]).execute()
        supabase.table("empresas").delete().eq("id", empresa["id"]).execute()
        raise
    perfil.pop("senha_hash", None)
    perfil["onboarding_pendente"] = True
    return perfil
