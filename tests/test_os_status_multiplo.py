from unittest.mock import MagicMock, patch

from modules.os import service


def test_status_com_virgula_filtra_por_varias_etapas():
    q = MagicMock()
    for m in ("select", "eq", "in_", "or_", "gte", "lte", "order", "range", "neq", "ilike"):
        getattr(q, m).return_value = q
    q.execute.return_value = MagicMock(data=[], count=0)
    with patch.object(service.supabase, "table", return_value=q):
        try:
            service.listar_os("emp", status="orcamento,EXECUCAO")
        except Exception:
            pass
    q.in_.assert_any_call("status", ["ORCAMENTO", "EXECUCAO"])
