"""Migration 111: confere o conteúdo do SQL (sem banco)."""
from pathlib import Path

SQL = (Path(__file__).resolve().parent.parent / "migrations" / "111_agenda.sql").read_text(encoding="utf-8")
TABELAS = ("agenda_configuracoes", "agenda_tipos_atendimento", "agenda_eventos")


def test_migration_111_define_tabelas_e_funcao():
    for t in TABELAS:
        assert f"CREATE TABLE IF NOT EXISTS public.{t}" in SQL
        assert f"ALTER TABLE public.{t} ENABLE ROW LEVEL SECURITY" in SQL
        assert f"REVOKE ALL ON public.{t} FROM PUBLIC, anon, authenticated" in SQL
    assert "CREATE OR REPLACE FUNCTION public.agenda_inserir_evento" in SQL
    assert "pg_advisory_xact_lock(hashtext(p_empresa::text))" in SQL
    # pico de ocupação (não só a contagem de sobrepostos) e só eventos ativos
    assert "'CONFIRMADO', 'CHEGOU'" in SQL
    assert "GREATEST(" in SQL
