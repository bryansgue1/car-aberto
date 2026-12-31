"""Data dictionary in plain language (Linguagem Simples): every field and every status value."""

CAMPOS = {
    "cod_imovel": "Código do imóvel no CAR. Formato UF-código IBGE do município-identificador.",
    "uf": "Estado.",
    "municipio": "Município onde o imóvel foi cadastrado.",
    "cod_municipio_ibge": "Código do município no IBGE (7 dígitos).",
    "status_imovel": "Situação do registro: AT = ativo, PE = pendente, CA = cancelado.",
    "condicao": "Em que etapa da análise o cadastro está (ver tabela de condições).",
    "tipo_imovel": "IRU = imóvel rural; AST = assentamento da reforma agrária; "
                   "PCT = território de povos e comunidades tradicionais.",
    "area_ha": "Área declarada pelo proprietário ou possuidor, em hectares.",
    "modulos_fiscais": "Área em módulos fiscais. Até 4 módulos é pequena propriedade, com regras "
                       "próprias no Código Florestal.",
    "dat_criacao": "Data em que a versão atual do cadastro foi enviada. Cada retificação cria uma "
                   "nova versão, então esta não é necessariamente a data da primeira inscrição.",
    "data_atualizacao": "Última alteração do registro no Sicar. Atenção: atualizações em lote do "
                        "próprio sistema também mudam esta data (ex.: 130 mil imóveis da Paraíba "
                        "com a mesma data, 05/01/2026 09:42).",
    "nota_qualidade": "CAR Aberto: nota de 0 a 100 calculada a partir dos alertas abaixo. "
                      "Não é avaliação oficial; aponta onde vale a pena olhar primeiro.",
    "quase_identico": "CAR Aberto: outro imóvel ativo cobre praticamente a mesma terra "
                      "(mais de 90% em comum). Provável cadastro em duplicidade.",
    "contido_em_outro": "CAR Aberto: mais de 90% deste imóvel está dentro de outro imóvel maior "
                        "ainda ativo (ex.: parte vendida ou herdada cadastrada sem retificar o original).",
    "contem_outros": "CAR Aberto: quantos imóveis menores estão quase inteiros dentro deste.",
    "sobreposicao_pct": "CAR Aberto: porcentagem da área sobreposta por outros imóveis rurais ativos. "
                        "Toques de borda (menos de 1%) são ignorados.",
    "geometria_invalida": "CAR Aberto: o desenho do imóvel tem erro técnico (ex.: linhas que se cruzam).",
    "perfil": "CAR Aberto: grupo de imóveis com padrão parecido, encontrado automaticamente.",
    "embargos_n": "CAR Aberto: número de embargos do IBAMA ou ICMBio cujo polígono se sobrepõe ao imóvel "
                  "(pelo menos 0,1 ha, ou metade do polígono embargado). Fonte: bases públicas de embargos. "
                  "Não guardamos nomes nem CPF/CNPJ dos autuados.",
    "desmat_pos2008_ha": "CAR Aberto: hectares de desmatamento mapeado pelo PRODES (INPE) dentro do imóvel, de "
                         "agosto de 2008 em diante (PRODES 2009+), por interseção exata. Conta a partir de 1 ha.",
    "mba_n": "CAR Aberto: número de alertas de desmatamento validados pelo MapBiomas Alerta dentro do imóvel "
             "(cada alerta tem laudo público com imagens antes e depois).",
    "mba_ha": "CAR Aberto: hectares desses alertas dentro do imóvel (interseção exata).",
    "mba_ultimo": "CAR Aberto: data de detecção do alerta MapBiomas mais recente no imóvel.",
    "mba_pos2019_ha": "CAR Aberto: hectares de alertas MapBiomas detectados após 31/07/2019 (marco do MCR 2-9-17).",
    "mba_pos_eudr_ha": "CAR Aberto: hectares de alertas MapBiomas detectados após 31/12/2020 (corte do EUDR).",
    "desmat_pos2019_asv_ha": "CAR Aberto: parte do desmatamento PRODES após 31/07/2019 (hectares) que fica dentro de uma "
                             "autorização de supressão (ASV ou uso alternativo do solo) do SINAFLOR/IBAMA vigente naquele "
                             "ano PRODES. O MCR 2-9-18 aceita a ASV; autorizações estaduais fora do SINAFLOR não aparecem.",
    "asv": "CAR Aberto: autorizações de supressão do SINAFLOR que tocam o imóvel (número, órgão, tipo, validade, "
           "sobreposição em ha). Sem nome nem CPF/CNPJ do detentor.",
    "desmat_pos2019_ha": "CAR Aberto: hectares de desmatamento PRODES dentro do imóvel após 31/07/2019 (PRODES 2020+), "
                         "o marco usado pelo Manual de Crédito Rural (seção 2-9, item 17). Conta a partir de 1 ha. "
                         "A restrição de crédito segue a lista oficial do MMA.",
    "desmat_ultimo_ano": "CAR Aberto: ano PRODES mais recente com desmatamento dentro do imóvel.",
    "deter_n": "CAR Aberto: alertas de desmatamento DETER (INPE) dentro do imóvel nos últimos 18 meses. O DETER cobre "
               "Amazônia e Cerrado e sai em poucos dias; o PRODES consolida o ano meses depois.",
    "deter_ha": "CAR Aberto: hectares desses alertas DETER dentro do imóvel (corte raso, com vegetação e mineração; "
                "degradação e cicatriz de queimada ficam de fora). Conta a partir de 1 ha.",
    "deter_ultimo": "CAR Aberto: data da imagem do alerta DETER mais recente dentro do imóvel.",
    "desmat_pos_eudr_ha": "CAR Aberto: hectares de desmatamento PRODES dentro do imóvel com certeza posteriores a "
                          "31/12/2020, o marco do Regulamento Europeu de Desmatamento (EUDR): PRODES 2022 em diante. "
                          "O PRODES mapeia vegetação nativa de qualquer tipo; o EUDR trata de floresta. Conta a partir de 1 ha.",
    "desmat_eudr_incerto_ha": "CAR Aberto: hectares do PRODES 2021 vistos em imagem posterior a 31/12/2020: o "
                              "desmatamento ocorreu entre 01/08/2020 e a data da imagem, e as fontes públicas não dizem "
                              "se foi antes ou depois do marco do EUDR. Os vistos até 31/12/2020 ficam fora.",
    "rl_ha": "Declarado no CAR: hectares de Reserva Legal (proposta, averbada ou aprovada e não averbada), "
             "somando cada hectare uma vez. Fonte: camadas temáticas da consulta pública do Sicar.",
    "vegetacao_nativa_ha": "Declarado no CAR: hectares de remanescente de vegetação nativa.",
    "consolidada_ha": "Declarado no CAR: hectares de área rural consolidada (uso anterior a 22/07/2008, Lei 12.651, art. 3º).",
    "app_ha": "Declarado no CAR: hectares de Área de Preservação Permanente (rios, nascentes, lagos, topos de morro, "
              "veredas, manguezais e as demais camadas de APP), somando cada hectare uma vez.",
    "app_recompor_ha": "Declarado no CAR: hectares da faixa de APP a recompor em área consolidada (art. 61-A da Lei "
                       "12.651), desenhada pelo próprio Sicar (camadas 'escadinha').",
    "rl_deficit_min_ha": "CAR Aberto: quanto falta, no mínimo, para a Reserva Legal chegar a 20% do imóvel (art. 12, II), "
                         "descontando também toda a APP declarada (o art. 15 permite contá-la). Só fora da Amazônia "
                         "Legal, onde o mínimo é um número único, e só acima de 4 módulos fiscais (art. 67).",
    "parecer": "CAR Aberto, só na verificação em lote, pelo Manual de Crédito Rural, seção 2-9: impedimento (CAR "
               "cancelado ou suspenso, embargo, terra indígena homologada ou regularizada, quilombo titulado, floresta "
               "pública tipo B acima de 15 módulos fiscais), condicionado (desmatamento após 31/07/2019, unidade de "
               "conservação ou floresta pública tipo B até 15 módulos: crédito só com documento), atencao (notificação "
               "sem resposta, passivo a regularizar, provável duplicado, desmatamento 2008 a 2019, terra indígena ou "
               "quilombo em fase anterior), ok (nada encontrado) ou nao_encontrado.",
    "motivos": "CAR Aberto, só na verificação em lote: os fatos que levaram ao parecer, com o item do Manual.",
    "areas_restritas": "CAR Aberto: terras indígenas (FUNAI), unidades de conservação (CNUC/MMA), territórios quilombolas "
                       "(INCRA) e florestas públicas tipo B (CNFP/SFB) sobrepostas ao imóvel em 1 ha ou 5% dele: nome, fase, "
                       "efeito no crédito, hectares e percentual.",
}

CONDICOES = {
    "Aguardando análise": "O cadastro foi enviado e ainda não foi analisado pelo órgão ambiental do estado.",
    "Em análise": "Um analista do estado está analisando o cadastro agora.",
    "Analisado, aguardando atendimento a notificação":
        "O estado analisou e encontrou pendências. O produtor foi notificado e precisa responder ou "
        "retificar o cadastro.",
    "Aguardando análise, após revisão ou atendimento da notificação":
        "O produtor respondeu à notificação; o cadastro voltou para a fila de análise.",
    "Analisado, em conformidade com a Lei nº 12.651/2012":
        "Analisado e regular perante o Código Florestal.",
    "Analisado, em conformidade com a Lei nº 12.651/2012, com ativos ambientais":
        "Regular e com vegetação nativa além do exigido (pode gerar Cota de Reserva Ambiental).",
    "Analisado, aguardando regularização ambiental (Lei nº 12.651/2012)":
        "Analisado; o imóvel precisa recompor ou compensar vegetação (Programa de Regularização Ambiental).",
    "Cancelado por decisão administrativa": "O órgão ambiental cancelou o cadastro.",
    "Cancelado por solicitação do proprietário/possuidor": "O próprio declarante pediu o cancelamento.",
}
