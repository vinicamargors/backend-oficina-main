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


def test_migration_113_tempo_na_etapa():
    sql = (Path(__file__).resolve().parent.parent / "migrations" / "113_os_etapa_alterada_em.sql").read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS etapa_alterada_em timestamptz" in sql
    # backfill com updated_at, sem disparar auditoria nem mexer no updated_at
    assert "COALESCE(updated_at, data_abertura, now())" in sql
    assert sql.index("DISABLE TRIGGER USER") < sql.index("SET etapa_alterada_em") < sql.index("ENABLE TRIGGER USER")
    assert "SET NOT NULL" in sql and "SET DEFAULT now()" in sql
    # só muda quando o status muda
    assert "BEFORE UPDATE OF status ON public.ordens_servico" in sql
    assert "NEW.status IS DISTINCT FROM OLD.status" in sql
    # a busca do Radar também enxerga a coluna
    assert "o.etapa_alterada_em" in sql and "o.mecanico_responsavel_id" in sql


def test_migration_114_feriados_brasil():
    sql = (Path(__file__).resolve().parent.parent / "migrations" / "114_feriados_brasil.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS public.feriados_brasil" in sql
    assert "UNIQUE (data, tipo, uf, codigo_ibge)" in sql  # alvo do upsert do importador
    assert "tipo IN ('NACIONAL','ESTADUAL','MUNICIPAL')" in sql
    assert "ENABLE ROW LEVEL SECURITY" in sql and "REVOKE ALL ON public.feriados_brasil FROM PUBLIC, anon, authenticated" in sql
