# =============================
# HORÁRIOS DA AGENDA (Dra. Luciana e Dr. Lucas) — livres + agendados, por dia   [NOVO 18/12/2026]
# Colar no ETL do TI Saúde DEPOIS dos blocos "AGENDA" e "PROCEDIMENTOS" (usa df_agenda e df_procedimentos).
# Gera bronze.agenda_horarios: 1 linha por horário LIVRE da grade + 1 linha por AGENDAMENTO (qualquer status),
# de hoje até 120 dias à frente, sem os dias do recesso.
# Livres: API do Paciente  GET /rest/agenda/horasDisponiveis/{id_usuario}?hash=HASH_PACIENTE&data=AAAA-MM-DD
#   (já desconta os horários ocupados). Usa o hash da API do PACIENTE, que é diferente do HASH principal.
# Status: classificação da documentação da API.
# =============================
import os

print("\n🗓️ Consultando horários livres da agenda (Dra. Luciana e Dr. Lucas)...")

# Hash da API do Paciente: variável de ambiente HASH_PACIENTE do Cloud Run Job
# (ou Secret Manager "tisaude-hash-paciente", o mesmo que a Celeste usa).
HASH_PACIENTE = os.environ.get("HASH_PACIENTE")
if not HASH_PACIENTE:
    # Lê o segredo pela API REST do Secret Manager (sem precisar do pacote google-cloud-secret-manager)
    import base64
    import google.auth
    from google.auth.transport.requests import AuthorizedSession
    credenciais, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    resp_segredo = AuthorizedSession(credenciais).get(
        f"https://secretmanager.googleapis.com/v1/projects/{PROJECT}/secrets/tisaude-hash-paciente/versions/latest:access")
    resp_segredo.raise_for_status()
    HASH_PACIENTE = base64.b64decode(resp_segredo.json()["payload"]["data"]).decode().strip()

PROFISSIONAIS_AGENDA = [  # id do USUÁRIO (horasDisponiveis) e id do CALENDÁRIO (agenda)
    {"profissional": "Dra. Luciana", "id_usuario": 29110, "id_calendario": 1},
    {"profissional": "Dr. Lucas",    "id_usuario": 79786, "id_calendario": 36},
]
DIAS_A_FRENTE_AGENDA = 120
RECESSO = (datetime(2026, 12, 19).date(), datetime(2027, 1, 10).date())  # clínica fechada; atualizar a cada ano
STATUS_AGENDA = {0: "Marcado", 1: "Em espera", 2: "Atendido", 3: "Confirmado", 4: "Solicitado",
                 5: "Em atendimento", -1: "Falta", -2: "Desmarcado"}
DIAS_SEMANA = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]


def tipo_do_procedimento(nome):
    n = (nome or "").upper()
    if "CONSULTA" in n:
        return "Consulta"
    if "RETORNO" in n:
        return "Retorno"
    if "AVALIA" in n:
        return "Avaliação"
    return "Outro"


hoje_agenda = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
dias_agenda = [hoje_agenda + timedelta(days=i) for i in range(DIAS_A_FRENTE_AGENDA + 1)]
dias_agenda = [d for d in dias_agenda if not (RECESSO[0] <= d <= RECESSO[1])]
nome_proc = dict(zip(pd.to_numeric(df_procedimentos["id"], errors="coerce"), df_procedimentos["tipo"]))

linhas_horarios = []

# 1) horários livres
for p in PROFISSIONAIS_AGENDA:
    for d in dias_agenda:
        url = f"{BASE}/rest/agenda/horasDisponiveis/{p['id_usuario']}?hash={HASH_PACIENTE}&data={d.isoformat()}"
        try:
            livres = get_json(url, tentativas=2, timeout=60)
        except RuntimeError:
            livres = []  # dia sem grade responde vazio; erro persistente também vira vazio
        for x in livres or []:
            linhas_horarios.append({
                "data": d, "dia_semana": DIAS_SEMANA[d.weekday()], "hora": str(x.get("horario", ""))[:5],
                "profissional": p["profissional"], "id_calendario": p["id_calendario"],
                "situacao": "Livre", "ocupa_horario": False, "tipo": None, "procedimento": None,
                "id_procedimento": None, "status": None, "status_descricao": None,
                "id_agendamento": None, "id_paciente": None, "marcado_por": None, "marcacao_hora": None,
            })
    print(f"  {p['profissional']}: livres lidos")

# 2) agendamentos (do df_agenda já extraído acima)
cal_para_prof = {p["id_calendario"]: p["profissional"] for p in PROFISSIONAIS_AGENDA}
dias_ok = set(dias_agenda)
ag = df_agenda.copy()
ag["idCalendario"] = pd.to_numeric(ag["idCalendario"], errors="coerce")
ag = ag[ag["idCalendario"].isin(cal_para_prof.keys()) & ag["data"].isin(dias_ok)]
if "deletado" in ag.columns:
    ag = ag[pd.to_numeric(ag["deletado"], errors="coerce").fillna(0) == 0]
for _, a in ag.iterrows():
    st = pd.to_numeric(a.get("status"), errors="coerce")
    st = None if pd.isna(st) else int(st)
    id_proc = pd.to_numeric(a.get("idProcedimento"), errors="coerce")
    proc = nome_proc.get(id_proc)
    linhas_horarios.append({
        "data": a["data"], "dia_semana": DIAS_SEMANA[a["data"].weekday()], "hora": str(a.get("hora") or "")[:5] or None,
        "profissional": cal_para_prof[int(a["idCalendario"])], "id_calendario": int(a["idCalendario"]),
        "situacao": "Agendado", "ocupa_horario": st not in (-1, -2), "tipo": tipo_do_procedimento(proc),
        "procedimento": proc, "id_procedimento": None if pd.isna(id_proc) else int(id_proc),
        "status": st, "status_descricao": STATUS_AGENDA.get(st),
        "id_agendamento": a.get("id"), "id_paciente": a.get("idPcte"),
        "marcado_por": a.get("marcadopor") or None, "marcacao_hora": a.get("marcacao_hora"),
    })

df_horarios = pd.DataFrame(linhas_horarios)
df_horarios = converter_inteiros(df_horarios, ["id_calendario", "id_procedimento", "status", "id_agendamento", "id_paciente"])
df_horarios = df_horarios.sort_values(["data", "profissional", "hora", "situacao"], na_position="last").reset_index(drop=True)
print(f"✅ Horários da agenda: {len(df_horarios)} linhas "
      f"({(df_horarios['situacao'] == 'Livre').sum()} livres, {(df_horarios['situacao'] == 'Agendado').sum()} agendados)")

# >>> E na seção "CARGA NO BIGQUERY", acrescentar:
# salvar_no_bigquery(df_horarios, "agenda_horarios")
