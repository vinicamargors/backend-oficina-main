"""Limite de requisições por chave (IP, telefone). Contador na memória do processo."""
import time
from collections import defaultdict, deque
from threading import Lock

from fastapi import HTTPException

# shortcut: memória por processo; trocar por Redis/Caddy se houver mais de 1 réplica
_acessos: dict[str, deque] = defaultdict(deque)
_trava = Lock()
_MAX_CHAVES = 10_000


def limitar(chave: str, maximo: int, janela_s: int) -> None:
    """Registra o acesso; passou de `maximo` dentro de `janela_s` segundos, 429."""
    agora = time.monotonic()
    with _trava:
        if len(_acessos) > _MAX_CHAVES:  # chaves antigas não crescem sem fim
            for k in [k for k, f in _acessos.items() if not f or agora - f[-1] > 86_400]:
                del _acessos[k]
        fila = _acessos[chave]
        while fila and agora - fila[0] > janela_s:
            fila.popleft()
        if len(fila) >= maximo:
            raise HTTPException(status_code=429, detail="Muitas tentativas. Tente de novo em alguns minutos.")
        fila.append(agora)
