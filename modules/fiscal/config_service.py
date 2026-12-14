"""Onboarding fiscal simplificado, upload de certificado A1 (.pfx) e link temporário para o contador."""
from __future__ import annotations

import base64
import os
import re
from typing import Any, Optional

import httpx
from fastapi import HTTPException

from core.database import supabase
from services.fiscal import obter_provedor_fiscal
from services.fiscal.corvo import CorvoFiscalProvider
from services.fiscal.mock_provider import MockFiscalProvider
from services.fiscal.pfx_utils import ler_metadados_pfx
from services.fiscal.provider import EmitentePayload
from services.fiscal.token_contador import gerar_token_contador, ler_token_contador
from .schemas import ContadorOnboardingSubmit, FiscalConfigUpdate

_CACHE_MUNICIPIOS: dict[str, tuple[str, str]] = {}


def _limpar_digitos(v: Optional[str]) -> str:
    return re.sub(r"\D", "", v or "")


def _resolver_municipio(cidade_ibge: Optional[str], cep: Optional[str] = None) -> tuple[str, str]:
    """Resolve `(nome_cidade, uf)` com cache em memória via IBGE/ViaCEP sem depender de coluna extra no banco."""
    ibge = _limpar_digitos(cidade_ibge)
    if ibge in _CACHE_MUNICIPIOS:
        return _CACHE_MUNICIPIOS[ibge]

    cep_limpo = _limpar_digitos(cep)
    if len(cep_limpo) == 8:
        try:
            with httpx.Client(timeout=3.0) as cli:
                r = cli.get(f"https://viacep.com.br/ws/{cep_limpo}/json/")
                if r.status_code == 200:
                    d = r.json()
                    if not d.get("erro") and d.get("localidade"):
                        ibge_viacep = _limpar_digitos(str(d.get("ibge") or ""))
                        res = (str(d["localidade"]), str(d.get("uf") or "").upper()[:2])
                        if ibge and ibge_viacep and ibge_viacep == ibge:
                            _CACHE_MUNICIPIOS[ibge] = res
                        return res
        except Exception:
            pass

    if len(ibge) == 7:
        try:
            with httpx.Client(timeout=3.0) as cli:
                r = cli.get(f"https://servicodados.ibge.gov.br/api/v1/localidades/municipios/{ibge}")
                if r.status_code == 200:
                    d = r.json()
                    nome = d.get("nome") or ""
                    uf = (((d.get("microrregiao") or {}).get("mesorregiao") or {}).get("UF") or {}).get("sigla") or ""
                    if nome:
                        res = (str(nome), str(uf).upper()[:2])
                        _CACHE_MUNICIPIOS[ibge] = res
                        return res
        except Exception:
            pass

    return "", ""


def _extrair_cep_e_numero(endereco: Optional[str]) -> tuple[str, str]:
    """Extrai CEP (8 dígitos) e número do logradouro de endereço em texto livre, quando existir."""
    txt = (endereco or "").strip()
    if not txt:
        return "", ""
    m_cep = re.search(r"\b(\d{5})-?(\d{3})\b", txt)
    cep = f"{m_cep.group(1)}{m_cep.group(2)}" if m_cep else ""
    sem_cep = re.sub(r"\b\d{5}-?\d{3}\b", "", txt).replace("[Número]", "")
    m_num = re.search(r",\s*(?:n[º°]?\.?\s*)?(\d{1,6}[A-Za-z]?)\b", sem_cep)
    numero = m_num.group(1) if m_num else ""
    return cep, numero


def _carregar_empresa_e_config(empresa_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    emp_rows = supabase.table("empresas").select("*").eq("id", empresa_id).limit(1).execute().data or []
    if not emp_rows:
        raise HTTPException(status_code=404, detail="Oficina não encontrada.")
    if emp_rows[0].get("ativo") is False:
        raise HTTPException(status_code=403, detail="Empresa inativa ou suspensa.")
    cfg_rows = (
        supabase.table("configuracoes_empresa")
        .select("*")
        .eq("empresa_id", empresa_id)
        .limit(1)
        .execute()
        .data
        or []
    )
    cfg = cfg_rows[0] if cfg_rows else {"empresa_id": empresa_id}
    return emp_rows[0], cfg


def _certificado_dispensado_sandbox() -> bool:
    try:
        prov = obter_provedor_fiscal()
        return isinstance(prov, MockFiscalProvider)
    except Exception:
        return False


def _ambiente_real() -> str:
    try:
        return obter_provedor_fiscal().ambiente
    except Exception:
        return "HOMOLOGACAO"


def certificado_valido_no_ambiente(cfg: dict[str, Any]) -> bool:
    """Certificado e empresa na Corvo são separados por ambiente: ao trocar a chave (teste <-> produção) o enviado deixa de valer."""
    if _certificado_dispensado_sandbox():
        return True
    tem = bool(cfg.get("certificado_validade") or cfg.get("certificado_titular"))
    return tem and (cfg.get("fiscal_ambiente") or "HOMOLOGACAO") == _ambiente_real()


def _formatar_resposta_config(emp: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    cert_validade = cfg.get("certificado_validade")
    tem_certificado = bool(cert_validade or cfg.get("certificado_titular")) and certificado_valido_no_ambiente(cfg)
    cep_end, num_end = _extrair_cep_e_numero(emp.get("endereco"))
    cep_atual = cfg.get("cep") or cep_end
    num_atual = cfg.get("numero_endereco") or num_end
    cert_ok = certificado_valido_no_ambiente(cfg)
    return {
        "empresa_id": emp["id"],
        "nome_fantasia": emp.get("nome_fantasia") or "",
        "razao_social": emp.get("razao_social") or emp.get("nome_fantasia") or "",
        "cnpj": emp.get("cnpj") or "",
        "inscricao_estadual": cfg.get("inscricao_estadual") or emp.get("inscricao_estadual") or "",
        "inscricao_municipal": cfg.get("inscricao_municipal") or "",
        "regime_tributario": cfg.get("regime_tributario") or 1,
        "cep": cep_atual,
        "logradouro": cfg.get("logradouro") or "",
        "numero_endereco": num_atual,
        "complemento": cfg.get("complemento") or "",
        "bairro": cfg.get("bairro") or "",
        "cidade_ibge": cfg.get("cidade_ibge") or "",
        "uf": cfg.get("uf") or "",
        "cnae_principal": cfg.get("cnae_principal") or "4520001",
        "item_lista_servico": cfg.get("item_lista_servico") or "14.01",
        "serie_nfe": cfg.get("serie_nfe") or 1,
        "proximo_numero_nfe": cfg.get("proximo_numero_nfe") or 1,
        "serie_nfse": cfg.get("serie_nfse") or "1",
        "proximo_numero_nfse": cfg.get("proximo_numero_nfse") or 1,
        "fiscal_provider": cfg.get("fiscal_provider") or "corvo",
        "fiscal_provider_id": cfg.get("fiscal_provider_id"),
        "fiscal_ambiente": _ambiente_real(),
        "aliquota_simples": cfg.get("aliquota_simples"),
        "certificado_ativo": tem_certificado,
        "certificado_validade": cert_validade,
        "certificado_titular": cfg.get("certificado_titular"),
        "pronto_para_emitir": bool(
            cert_ok
            and len(_limpar_digitos(emp.get("cnpj"))) == 14
            and _limpar_digitos(cep_atual)
            and _limpar_digitos(cfg.get("cidade_ibge"))
        ),
    }


def obter_config_fiscal(empresa_id: str) -> dict[str, Any]:
    emp, cfg = _carregar_empresa_e_config(empresa_id)
    return _formatar_resposta_config(emp, cfg)


def _sincronizar_emitente_no_provedor(emp: dict[str, Any], cfg: dict[str, Any]) -> Optional[str]:
    cnpj = _limpar_digitos(emp.get("cnpj"))
    if len(cnpj) != 14 or not _limpar_digitos(cfg.get("cidade_ibge")):
        return cfg.get("fiscal_provider_id")

    cep_end, num_end = _extrair_cep_e_numero(emp.get("endereco"))
    cep_atual = _limpar_digitos(cfg.get("cep") or cep_end)
    cidade_nome, cidade_uf = _resolver_municipio(cfg.get("cidade_ibge"), cep_atual)

    provider = obter_provedor_fiscal()
    outras = (
        supabase.table("configuracoes_empresa").select("fiscal_provider_id").neq("empresa_id", str(emp["id"])).not_.is_("fiscal_provider_id", "null").execute().data
        or []
    )
    payload = EmitentePayload(
        ids_em_uso=frozenset(str(o["fiscal_provider_id"]) for o in outras),
        cnpj=cnpj,
        razao_social=(emp.get("razao_social") or emp.get("nome_fantasia") or "Oficina"),
        inscricao_estadual=cfg.get("inscricao_estadual") or emp.get("inscricao_estadual"),
        inscricao_municipal=cfg.get("inscricao_municipal"),
        regime_tributario=int(cfg.get("regime_tributario") or 1),
        serie_nfe=int(cfg.get("serie_nfe") or 1),
        empresa_id=str(emp["id"]),
        aliquota_simples=cfg.get("aliquota_simples"),
        endereco={
            "zip_code": cep_atual,
            "street": cfg.get("logradouro") or "",
            "number": cfg.get("numero_endereco") or num_end or "S/N",
            "complement": cfg.get("complemento") or "",
            "neighborhood": cfg.get("bairro") or "",
            "city_code": _limpar_digitos(cfg.get("cidade_ibge")),
            "city": cidade_nome,
            "state": (cfg.get("uf") or cidade_uf or "").upper()[:2],
        },
    )
    provider_id_atual = cfg.get("fiscal_provider_id")
    if provider_id_atual and cfg.get("fiscal_provider") and cfg.get("fiscal_provider") != provider.nome:
        # Se mudou de provedor (ex: mock -> corvo), força novo cadastro no provedor ativo
        provider_id_atual = None
    ambiente = provider.ambiente
    # Só a Corvo tem ambientes reais: o mock (fallback sem chave) nunca invalida nem regrava o estado da Corvo.
    trocou_ambiente = (
        provider.nome == "corvo"
        and bool(cfg.get("fiscal_provider_id") or cfg.get("certificado_titular") or cfg.get("certificado_validade"))
        and (cfg.get("fiscal_ambiente") or "HOMOLOGACAO") != ambiente
    )
    if trocou_ambiente:
        # fiscal_ambiente guarda o ambiente em que o fiscal_provider_id foi criado; empresa e certificado não valem no outro.
        provider_id_atual = None
    provider_id = provider.cadastrar_ou_atualizar_emitente(payload, provider_id_atual)
    if provider_id and (
        provider_id != cfg.get("fiscal_provider_id")
        or cfg.get("fiscal_provider") != provider.nome
        or (provider.nome == "corvo" and (cfg.get("fiscal_ambiente") or "HOMOLOGACAO") != ambiente)
    ):
        upd: dict[str, Any] = {"fiscal_provider": provider.nome, "fiscal_provider_id": provider_id}
        if provider.nome == "corvo":
            upd["fiscal_ambiente"] = ambiente
        if trocou_ambiente:
            upd.update({"certificado_titular": None, "certificado_validade": None})
        supabase.table("configuracoes_empresa").update(upd).eq("empresa_id", emp["id"]).execute()
    return provider_id


def atualizar_config_fiscal(
    empresa_id: str,
    dados: FiscalConfigUpdate,
    usuario: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    emp, cfg = _carregar_empresa_e_config(empresa_id)
    campos = dados.model_dump(exclude_unset=True, mode="json")
    campos.pop("fiscal_ambiente", None)  # definido pela chave da Corvo, não pelo usuário
    if "cep" in campos and campos["cep"]:
        campos["cep"] = _limpar_digitos(campos["cep"])
    if "cidade_ibge" in campos and campos["cidade_ibge"]:
        campos["cidade_ibge"] = _limpar_digitos(campos["cidade_ibge"])
    if "uf" in campos and campos["uf"]:
        campos["uf"] = campos["uf"].strip().upper()[:2]

    if campos:
        if cfg.get("id"):
            supabase.table("configuracoes_empresa").update(campos).eq("empresa_id", empresa_id).execute()
        else:
            supabase.table("configuracoes_empresa").insert({"empresa_id": empresa_id, **campos}).execute()

    emp, cfg = _carregar_empresa_e_config(empresa_id)
    if campos:
        try:
            _sincronizar_emitente_no_provedor(emp, cfg)
            emp, cfg = _carregar_empresa_e_config(empresa_id)
        except HTTPException:
            # Permite salvar os dados locais mesmo se a integração externa ainda estiver em configuração
            pass
    return _formatar_resposta_config(emp, cfg)


def enviar_certificado_a1(empresa_id: str, pfx_bytes: bytes, senha: str) -> dict[str, Any]:
    emp, cfg = _carregar_empresa_e_config(empresa_id)
    meta = ler_metadados_pfx(pfx_bytes, senha, cnpj_esperado=emp.get("cnpj"))
    provider_id = _sincronizar_emitente_no_provedor(emp, cfg)
    provider = obter_provedor_fiscal()
    if provider_id:
        provider.enviar_certificado_a1(provider_id, pfx_bytes, senha)

    atualizacao = {
        "certificado_titular": meta.get("titular") or "Certificado A1",
        "certificado_validade": meta.get("validade"),
        "fiscal_provider": provider.nome,
        **({"fiscal_ambiente": provider.ambiente} if provider.nome == "corvo" else {}),
        **({"fiscal_provider_id": provider_id} if provider_id else {}),
    }
    if cfg.get("id"):
        supabase.table("configuracoes_empresa").update(atualizacao).eq("empresa_id", empresa_id).execute()
    else:
        supabase.table("configuracoes_empresa").insert({"empresa_id": empresa_id, **atualizacao}).execute()

    return {
        "sucesso": True,
        "titular": atualizacao["certificado_titular"],
        "validade": atualizacao["certificado_validade"],
        "mensagem": "Certificado digital A1 validado e enviado com segurança.",
    }


def gerar_link_contador(empresa_id: str) -> dict[str, str]:
    _carregar_empresa_e_config(empresa_id)
    token, _ = gerar_token_contador(empresa_id, dias_validade=7)
    caminho = f"/?modo=contador&token={token}"
    base = os.getenv("FRONTEND_URL", "http://localhost:5173").rstrip("/")
    return {"token": token, "caminho": caminho, "url": f"{base}{caminho}"}


def obter_info_contador(token: str) -> dict[str, Any]:
    empresa_id = ler_token_contador(token)
    if not empresa_id:
        raise HTTPException(status_code=404, detail="Link do contador inválido ou expirado (validade de 7 dias).")
    return obter_config_fiscal(empresa_id)


def salvar_onboarding_contador(token: str, dados: ContadorOnboardingSubmit) -> dict[str, Any]:
    empresa_id = ler_token_contador(token)
    if not empresa_id:
        raise HTTPException(status_code=404, detail="Link do contador inválido ou expirado (validade de 7 dias).")

    cfg_payload = FiscalConfigUpdate(**dados.model_dump(exclude={"certificado_pfx_base64", "certificado_senha", "fiscal_ambiente"}, exclude_unset=True))
    res = atualizar_config_fiscal(empresa_id, cfg_payload)

    if dados.certificado_pfx_base64:
        try:
            b64 = dados.certificado_pfx_base64.split(",")[-1].strip()
            pfx_bytes = base64.b64decode(b64)
        except Exception:
            raise HTTPException(status_code=400, detail="Arquivo .pfx em formato inválido.")
        enviar_certificado_a1(empresa_id, pfx_bytes, dados.certificado_senha or "")
        res = obter_config_fiscal(empresa_id)

    return {"sucesso": True, "config": res, "mensagem": "Dados fiscais salvos com sucesso!"}
