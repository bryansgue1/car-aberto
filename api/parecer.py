"""The verdict on a CAR record under the Manual de Crédito Rural, section 2-9, as SQL over the
`imoveis` columns. Used by the API (/lote, /imovel, /fila, /gleba, PDF) and the daily monitor.
"""

# Verdict following the Manual de Crédito Rural, section 2-9
# (Atualização 756, 15/05/2026). Item numbers below are that section's.
#   impedimento   MCR forbids credit: CAR cancelled or suspended (item 3), environmental embargo
#                 (10), Terra Indígena homologada/regularizada (7), titled quilombo land (8),
#                 Tipo B public forest on a record above 15 fiscal modules (14)
#   condicionado  credit only with a document the applicant provides: native vegetation cleared
#                 after 31/07/2019 (17-18: ASV, PRAD/PRA, TAC, TCA or remote-sensing report),
#                 conservation unit (5: Plano de Manejo), Tipo B forest up to 15 modules (15)
#   atencao       not an impediment, but worth a look: pending notification, environmental
#                 liability, probable duplicate, deforestation 2008-2019, indigenous or quilombo
#                 land in an earlier phase, recent DETER alerts not yet consolidated by PRODES
#   ok            nothing found in the sources checked; nao_encontrado: no CAR record
# Not checked: the employers' register of slave-like labour (item 4), which is about the person
# (the portfolio page checks it in the browser).
# Clearing after 31/07/2019 inside a SINAFLOR authorisation valid in that PRODES year (item 18 accepts
# the ASV) is subtracted: if less than 1 ha is left, the verdict drops to atencao, naming the
# authorisation, since the applicant must still show it.
SEM_ASV = "(coalesce(desmat_pos2019_ha, 0) - coalesce(desmat_pos2019_asv_ha, 0))"
ASV_TXT = ("array_to_string(list_transform(list_filter(coalesce(asv, []), lambda a: a.sobreposicao_ha > 0)[1:3], "
           "lambda a: 'nº ' || a.numero || ' (' || strftime(a.inicio, '%d/%m/%Y') || ' a ' || strftime(a.fim, '%d/%m/%Y') || ')'), ', ')")
AREAS = "coalesce(areas_restritas, [])"
TEM = lambda efeito: f"len(list_filter({AREAS}, lambda a: a.efeito = '{efeito}')) > 0"
DEC = lambda x, n=1: f"replace(round({x}, {n})::VARCHAR, '.', ',')"
EMB_HA = "coalesce(list_sum(list_transform(embargos, lambda e: e.sobreposicao_ha)), 0)"
EMB_PCT = f"100 * {EMB_HA} / nullif(area_ha, 0)"
# Item 12: until 30/06/2027 an embargo does not block credit if it covers at most 5% of the
# property (and at most 20 ha for embargoes notified from 02/01/2025) and the CAR is active and
# awaiting analysis; the applicant must also show fines paid, a recovery project filed and the
# area fenced off, which no public layer says.
EMB_EXCECAO = (f"current_date <= DATE '2027-06-30' AND status_imovel = 'AT' AND condicao = 'Aguardando análise' "
               f"AND {EMB_PCT} <= 5 AND ({EMB_HA} <= 20 OR NOT "
               "coalesce(list_bool_or(list_transform(embargos, lambda e: e.data >= DATE '2025-01-02')), false))")
# Item 17: when the deforestation check starts, by size in fiscal modules.
DESMAT_DESDE = ("CASE WHEN modulos_fiscais > 15 THEN '04/01/2027' WHEN modulos_fiscais > 4 THEN '01/07/2027' "
                "ELSE '03/01/2028' END")
AREA_TXT = f"""array_to_string(list_transform({AREAS}, lambda a:
    CASE a.camada WHEN 'terra_indigena' THEN 'Terra Indígena ' WHEN 'unidade_conservacao' THEN ''
                  WHEN 'quilombola' THEN 'território quilombola, ' ELSE 'Floresta Pública Tipo B, ' END
    || a.nome || ' (' || a.situacao || '): ' || {DEC('a.ha')} || ' ha, ' || {DEC('a.pct')} || '% do imóvel'
    || CASE WHEN a.camada = 'terra_indigena' AND a.efeito = 'impedimento'
              THEN ', impede crédito (MCR 2-9-7), salvo proponente indígena desta terra'
            WHEN a.camada = 'terra_indigena' THEN ', fase que ainda não impede crédito'
            WHEN a.camada = 'quilombola' AND a.efeito = 'impedimento'
              THEN ', impede crédito (MCR 2-9-8), salvo proponente da comunidade'
            WHEN a.camada = 'quilombola' THEN ', território ainda não titulado'
            WHEN a.camada = 'unidade_conservacao'
              THEN ', crédito só se a atividade seguir o Plano de Manejo (MCR 2-9-5)'
            WHEN a.efeito = 'impedimento' THEN ', impede crédito acima de 15 módulos fiscais (MCR 2-9-14)'
            ELSE ', permitido até 15 módulos fiscais mantendo a vegetação nativa e sem financiar dentro da área (MCR 2-9-15)'
       END), '; ')"""
PARECER = f"""CASE
    WHEN cod_imovel IS NULL THEN 'nao_encontrado'
    WHEN status_imovel IN ('CA', 'SU') OR condicao LIKE 'Cancelado%' OR coalesce(embargos_n, 0) > 0
      OR {TEM('impedimento')} THEN 'impedimento'
    WHEN {SEM_ASV} >= 1 OR {TEM('condicionado')} THEN 'condicionado'
    WHEN condicao LIKE 'Analisado, aguardando%' OR quase_identico OR contido_em_outro
      OR coalesce(desmat_pos2008_ha, 0) > 0 OR coalesce(deter_ha, 0) >= 1 OR coalesce(mba_pos2019_ha, 0) >= 1
      OR {TEM('atencao')} THEN 'atencao'
    ELSE 'ok' END"""
MOTIVOS = f"""concat_ws('; ',
    CASE WHEN status_imovel = 'CA' OR condicao LIKE 'Cancelado%' THEN 'CAR cancelado: impede crédito (MCR 2-9-3)' END,
    CASE WHEN status_imovel = 'SU' THEN 'CAR suspenso: impede crédito (MCR 2-9-3)' END,
    CASE WHEN embargos_n > 0 THEN embargos_n || ' embargo(s) IBAMA/ICMBio '
         -- an embargo recorded as a point or a tiny polygon lies inside the record with no area of its own
         || CASE WHEN {EMB_HA} < 0.01 THEN 'pontual(is), dentro do imóvel'
                 ELSE 'sobre ' || {DEC(EMB_HA, 2)} || ' ha ('
                      || CASE WHEN {EMB_PCT} < 0.1 THEN 'menos de 0,1' ELSE {DEC(EMB_PCT)} END || '% do imóvel)' END
         || ': impede crédito (MCR 2-9-10)'
         || CASE WHEN {EMB_EXCECAO} THEN ', mas até 30/06/2027 cabe a exceção do MCR 2-9-12 se houver multas pagas, '
                 || 'projeto de recuperação protocolado e área isolada' ELSE '' END END,
    nullif({AREA_TXT}, ''),
    CASE WHEN desmat_pos2019_ha >= 1 THEN {DEC('desmat_pos2019_ha')} || ' ha desmatados após 31/07/2019 (PRODES)'
         || CASE WHEN desmat_pos2019_asv_ha > 0 THEN ', dos quais ' || {DEC('desmat_pos2019_asv_ha')}
                 || ' ha dentro de autorização de supressão vigente no SINAFLOR (' || {ASV_TXT} || ')' ELSE '' END
         || CASE WHEN {SEM_ASV} >= 1
                 THEN ': crédito exige ASV, PRAD/PRA, TAC, TCA ou laudo (MCR 2-9-18), verificação obrigatória para o porte deste imóvel a partir de '
                      || {DESMAT_DESDE}
                 ELSE ': coberto por autorização; apresentar a ASV ao banco (MCR 2-9-18)' END END,
    CASE WHEN desmat_pos2008_ha > 0 AND coalesce(desmat_pos2019_ha, 0) < 1
         THEN {DEC('desmat_pos2008_ha')} || ' ha desmatados entre 2008 e 2019 (PRODES)' END,
    CASE WHEN deter_ha >= 1 THEN {DEC('deter_ha')} || ' ha em alertas DETER/INPE até '
         || strftime(deter_ultimo, '%d/%m/%Y') || ': desmatamento recente, ainda não consolidado no PRODES' END,
    CASE WHEN mba_pos2019_ha >= 1 THEN {DEC('mba_pos2019_ha')} || ' ha em alertas MapBiomas Alerta validados detectados após 31/07/2019 ('
         || mba_n || ' alerta(s) no imóvel, o último em ' || strftime(mba_ultimo, '%d/%m/%Y') || ')'
         || ': laudo público em plataforma.alerta.mapbiomas.org' END,
    CASE WHEN condicao = 'Analisado, aguardando atendimento a notificação' THEN 'notificação do órgão sem resposta' END,
    CASE WHEN condicao LIKE 'Analisado, aguardando regularização%' THEN 'passivo ambiental a regularizar (PRA)' END,
    CASE WHEN quase_identico THEN 'provável cadastro duplicado' END,
    CASE WHEN contido_em_outro THEN 'dentro de outro imóvel ativo' END,
    CASE WHEN cod_imovel IS NULL THEN 'nenhum imóvel do CAR para esta entrada' END)"""
PARECERES = ("impedimento", "condicionado", "atencao", "ok", "nao_encontrado")
