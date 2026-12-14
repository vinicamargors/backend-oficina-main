"""Convite de equipe por link: offline, com um banco falso em memória."""
import re
import pytest
from fastapi import HTTPException

from modules.usuarios import convites
from modules.usuarios.schemas import ConviteAceitar, ConviteCreate


class _Q:
    def __init__(self, db, nome):
        self.db, self.nome, self.f, self.op, self.patch = db, nome, [], "select", None

    def select(self, *_): return self
    def insert(self, row): self.op, self.patch = "insert", row; return self
    def update(self, patch): self.op, self.patch = "update", patch; return self
    def eq(self, c, v): self.f.append(lambda r: str(r.get(c)) == str(v)); return self
    def is_(self, c, _): self.f.append(lambda r: r.get(c) is None); return self
    def gt(self, c, v): self.f.append(lambda r: r.get(c) > v); return self

    def execute(self):
        rows = self.db.setdefault(self.nome, [])
        if self.op == "insert":
            rows.append({"id": f"c{len(rows)+1}", "usado_em": None, **self.patch})
            return type("R", (), {"data": [rows[-1]]})
        achados = [r for r in rows if all(f(r) for f in self.f)]
        if self.op == "update":
            for r in achados: r.update(self.patch)
        return type("R", (), {"data": achados})


@pytest.fixture
def db(monkeypatch):
    dados = {"empresas": [{"id": "e1", "nome_fantasia": "Oficina Teste"}]}
    monkeypatch.setattr(convites, "supabase", type("S", (), {"table": lambda self, n: _Q(dados, n)})())
    monkeypatch.setattr(convites, "_garantir_telefone_unico", lambda *_: None)
    criados = []
    monkeypatch.setattr(convites, "criar_usuario", lambda u, emp: criados.append((u, emp)))
    dados["_criados"] = criados
    return dados


def _gerar(db, **kw):
    base = dict(nome="Carlos", email="carlos@x.com", telefone="(11) 99999-8888", cargo="MECANICO")
    r = convites.gerar_convite("e1", ConviteCreate(**{**base, **kw}), "u1")
    return re.search(r"token=(.+)$", r["url"]).group(1), r


def test_gera_link_aleatorio_e_guarda_so_o_hash(db):
    t1, r = _gerar(db)
    t2, _ = _gerar(db)
    assert t1 != t2 and len(t1) >= 40 and "/?modo=convite&token=" in r["url"]
    assert t1 not in str(db["convites_equipe"])
    assert db["convites_equipe"][0]["telefone"] == "11999998888"


def test_master_nao_pode_ser_convidado():
    with pytest.raises(Exception):
        ConviteCreate(nome="X Y", cargo="master")


def test_obter_mostra_dados_semipreenchidos(db):
    t, _ = _gerar(db)
    info = convites.obter_convite(t)
    assert info == {**info, "oficina": "Oficina Teste", "cargo": "MECANICO", "nome": "Carlos",
                    "email": "carlos@x.com", "telefone": "11999998888"}


def test_aceitar_cria_usuario_com_cargo_do_convite_e_e_uso_unico(db):
    t, _ = _gerar(db)
    convites.aceitar_convite(t, ConviteAceitar(nome="Carlos Silva", email="novo@x.com", senha="segredo1"))
    (u, emp), = db["_criados"]
    assert (u.cargo, u.nome, u.email, u.telefone, emp) == ("MECANICO", "Carlos Silva", "novo@x.com", "11999998888", "e1")
    for acao in (lambda: convites.obter_convite(t),
                 lambda: convites.aceitar_convite(t, ConviteAceitar(nome="Outro", email="o@x.com", senha="segredo1"))):
        with pytest.raises(HTTPException) as e:
            acao()
        assert e.value.status_code == 404


def test_token_inexistente_e_vencido_dao_a_mesma_mensagem(db):
    t, _ = _gerar(db)
    db["convites_equipe"][0]["expira_em"] = "2000-01-01T00:00:00+00:00"
    msgs = set()
    for tok in (t, "naoexiste"):
        with pytest.raises(HTTPException) as e:
            convites.obter_convite(tok)
        msgs.add((e.value.status_code, e.value.detail))
    assert len(msgs) == 1


def test_falha_na_criacao_libera_o_convite_para_nova_tentativa(db, monkeypatch):
    t, _ = _gerar(db)
    def falha(*_): raise HTTPException(status_code=409, detail="E-mail já cadastrado.")
    monkeypatch.setattr(convites, "criar_usuario", falha)
    with pytest.raises(HTTPException):
        convites.aceitar_convite(t, ConviteAceitar(nome="Carlos", email="a@x.com", senha="segredo1"))
    assert convites.obter_convite(t)["cargo"] == "MECANICO"
