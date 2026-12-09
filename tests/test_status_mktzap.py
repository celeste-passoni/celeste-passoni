"""09/12/2026: status de entrega dos templates enviados pelo MarketZap (funil contava todos como não entregues)."""
import json
from datetime import datetime, timedelta, timezone

from celeste.jobs import status_mktzap as sm

T0 = datetime(2026, 12, 8, 14, 50, 28, tzinfo=timezone.utc)


def _msg(id_, quando, status, hsm=True, operador=1, erro=None):
    md = {"message_id": f"wamid.{id_}", "type": "text"}
    if hsm:
        md["hsm"] = {"header_type": None}
    return {"id": id_, "created_at": quando.strftime("%Y-%m-%dT%H:%M:%S.000Z"), "updated_at": quando.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "metadata": json.dumps(md), "sent_by_operator": operador, "sent_by_auto": 0, "message_status": status,
            "message_status_failed_reason": erro}


def test_so_mensagem_hsm_enviada_pela_clinica_conta():
    ms = [_msg(1, T0, None, hsm=False, operador=0), _msg(2, T0, "Lido"), _msg(3, T0, "Lido", hsm=False)]
    assert [h["id"] for h in sm.mensagens_hsm(ms)] == [2]


def test_casa_pelo_horario_e_traduz_o_status():
    hsm = sm.mensagens_hsm([_msg(10, T0 + timedelta(seconds=3), "Entregue"), _msg(11, T0 + timedelta(days=1), "Lido"),
                            _msg(12, T0 + timedelta(days=2), "Erro", erro="131049")])
    envios = [{"wamid": "mktzap-a", "em": T0}, {"wamid": "mktzap-b", "em": T0 + timedelta(days=1, seconds=-2)},
              {"wamid": "mktzap-c", "em": T0 + timedelta(days=2)}, {"wamid": "mktzap-d", "em": T0 + timedelta(hours=5)}]
    r = sm.casar(envios, hsm)
    assert r["mktzap-a"]["status"] == "delivered" and r["mktzap-b"]["status"] == "read"
    assert r["mktzap-c"]["status"] == "failed" and r["mktzap-c"]["erro"] == "131049"
    assert "mktzap-d" not in r          # nenhuma mensagem HSM perto do horário
    assert r["mktzap-a"]["meta_wamid"] == "wamid.10"


def test_mensagem_sem_status_e_mensagem_repetida_nao_casam():
    hsm = sm.mensagens_hsm([_msg(20, T0, None)])
    assert sm.casar([{"wamid": "mktzap-x", "em": T0}], hsm) == {}
    hsm = sm.mensagens_hsm([_msg(21, T0, "Lido")])
    r = sm.casar([{"wamid": "mktzap-1", "em": T0}, {"wamid": "mktzap-2", "em": T0 + timedelta(minutes=1)}], hsm)
    assert list(r) == ["mktzap-1"]       # a mesma mensagem não vale para dois envios
