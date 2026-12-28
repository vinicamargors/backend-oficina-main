import asyncio
import contextlib
import logging
import os

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from postgrest.exceptions import APIError
from fastapi.exceptions import RequestValidationError
from core.errors import supabase_exception_handler, validacao_exception_handler

from modules.formas_pagamento import router as formas_pagamento_router
from modules.clientes import router as clientes_router
from modules.veiculos import router as veiculos_router
from modules.os import router as os_router
from modules.os import service as os_service
from modules.estoque import router as estoque_router
from modules.empresas import router as empresas_router
from modules.usuarios import router as usuarios_router
from modules.logs import router as logs_router
from modules.dashboards import router as dashboards_router
from modules.financeiro import router as financeiro_router
from modules.transacoes_financeiras import router as transacoes_financeiras_router
from modules.equipe import router as equipe_router
from modules.agenda import router as agenda_router
from modules.bot import router as bot_router
from modules.assinaturas import router as assinaturas_router
from modules.admin import router as admin_router
from modules.equipe import service as equipe_service
from modules.fiscal import config_router as fiscal_config_router, notas_router as notas_fiscais_router


@contextlib.asynccontextmanager
async def _lifespan(_app: FastAPI):
    parar = asyncio.Event()

    async def _loop_avaliacoes():
        while not parar.is_set():
            try:
                await asyncio.to_thread(equipe_service.processar_avaliacoes_automaticas)
            except Exception as exc:
                logging.getLogger("mecanify.equipe").warning("Falha no ciclo automático de avaliações: %r", exc)
            try:
                await asyncio.wait_for(parar.wait(), timeout=1800.0)
            except asyncio.TimeoutError:
                pass

    async def _loop_orcamentos_vencidos():
        while not parar.is_set():
            try:
                n = await asyncio.to_thread(os_service.recusar_vencidos)
                if n:
                    logging.getLogger("mecanify.os").info("Varredura de 90 dias: %s orçamento(s) recusado(s).", n)
            except Exception as exc:
                logging.getLogger("mecanify.os").warning("Falha na varredura de orçamentos vencidos: %r", exc)
            try:
                await asyncio.wait_for(parar.wait(), timeout=1800.0)
            except asyncio.TimeoutError:
                pass

    tarefas = [asyncio.create_task(_loop_avaliacoes()), asyncio.create_task(_loop_orcamentos_vencidos())]
    try:
        yield
    finally:
        parar.set()
        for tarefa in tarefas:
            tarefa.cancel()
        for tarefa in tarefas:
            with contextlib.suppress(asyncio.CancelledError):
                await tarefa


app = FastAPI(title="Oficina API", description="Monólito Modular focado em eficiência", lifespan=_lifespan)

# Tradutor de erros do Supabase
app.add_exception_handler(APIError, supabase_exception_handler)
app.add_exception_handler(RequestValidationError, validacao_exception_handler)

# Conexão com o Supabase caiu/expirou: 503 (a tela repete leituras), em vez de 500 sem cabeçalho CORS.
async def _servico_indisponivel(request, exc):
    logging.getLogger("uvicorn.error").warning("Falha de conexão com o Supabase em %s: %r", request.url.path, exc)
    return JSONResponse(status_code=503, content={"detail": "Banco de dados temporariamente indisponível. Tente novamente."})
app.add_exception_handler(httpx.TransportError, _servico_indisponivel)

# 1. MIDDLEWARE DO CORS (Aduana de liberação do React)
# ALLOWED_ORIGINS restringe as origens permitidas; sem a variável, fecha por padrão em https://app.mecanify.com.br.
# Vazio ("") fecha o CORS de vez.
_origens = os.getenv("ALLOWED_ORIGINS")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://app.mecanify.com.br"] if _origens is None else [o.strip() for o in _origens.split(",") if o.strip()],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# Registro de todas as rotas (Os galpões da fábrica)
app.include_router(clientes_router.router, prefix="/api/v1/clientes", tags=["Clientes"])
app.include_router(veiculos_router.router, prefix="/api/v1/veiculos", tags=["Veículos"])
app.include_router(os_router.router, prefix="/api/v1/os", tags=["Ordens de Serviço"])
app.include_router(estoque_router.router, prefix="/api/v1/estoque", tags=["Estoque"])
app.include_router(empresas_router.router, prefix="/api/v1/empresas", tags=["Empresas / SaaS"])
app.include_router(usuarios_router.onboarding_router, prefix="/api/v1/usuarios", tags=["Usuários / RH"])
app.include_router(usuarios_router.convite_publico_router, prefix="/api/v1/usuarios", tags=["Usuários / RH"])
app.include_router(usuarios_router.router, prefix="/api/v1/usuarios", tags=["Usuários / RH"])
app.include_router(logs_router.router, prefix="/api/v1/logs", tags=["Auditoria e Logs"])
app.include_router(dashboards_router.router, prefix="/api/v1/dashboards", tags=["Módulo Operacional / Dashboards"])
app.include_router(financeiro_router.router, prefix="/api/v1/financeiro", tags=["Módulo Estratégico / Financeiro"])
app.include_router(transacoes_financeiras_router.router, prefix="/api/v1/transacoes-financeiras", tags=["Contas a Pagar e Receber"])
app.include_router(equipe_router.router, prefix="/api/v1/equipe", tags=["Equipe, RH e Ponto"])
app.include_router(agenda_router.tv_publico_router, prefix="/api/v1/tv", tags=["Agenda / Modo TV"])
app.include_router(agenda_router.agenda_publico_router, prefix="/api/v1/agenda/publico", tags=["Agenda / Link público"])
app.include_router(agenda_router.router, prefix="/api/v1/agenda", tags=["Agenda"])
app.include_router(formas_pagamento_router.router, prefix="/api/v1/formas-pagamento", tags=["Formas de pagamento"])
app.include_router(bot_router.router, prefix="/api/v1/bot", tags=["Bot de Atendimento"])
app.include_router(bot_router.admin_router, prefix="/api/v1/admin/bot", tags=["Admin / Bot"])
app.include_router(assinaturas_router.planos_router, prefix="/api/v1/planos", tags=["Planos e Assinaturas"])
app.include_router(assinaturas_router.router, prefix="/api/v1/assinaturas", tags=["Planos e Assinaturas"])
app.include_router(assinaturas_router.webhooks_router, prefix="/api/v1/webhooks", tags=["Webhooks"])
app.include_router(assinaturas_router.admin_router, prefix="/api/v1/admin/assinaturas", tags=["Admin / Assinaturas"])
app.include_router(admin_router.router, prefix="/api/v1/admin", tags=["Admin / Backoffice"])
app.include_router(fiscal_config_router, prefix="/api/v1/fiscal-config", tags=["Fiscal — Configuração"])
app.include_router(notas_fiscais_router, prefix="/api/v1/notas-fiscais", tags=["Fiscal — Notas Fiscais"])


# Liveness do processo (monitor externo e healthcheck do Docker). Não toca o banco de propósito:
# o Supabase fora do ar não deve fazer o orquestrador reiniciar a API em loop.
@app.get("/api/v1/health")
def health():
    return {"status": "ok"}


@app.get("/")
def read_root():
    return {"status": "Motor rodando livre de burocracia."}