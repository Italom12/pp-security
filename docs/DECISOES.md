# PP Security — decisões do projeto

Registro do que foi decidido, para continuar o trabalho em qualquer PC.
Data de início: 11/11/2026.

## Objetivo
VMS próprio com as mesmas funcionalidades do Intelbras Defense IA 4.0, porém:
- Reconhecimento facial e leitura de placas em **qualquer câmera** (não só câmeras/NVRs com IA embarcada).
- IA **local e offline**: sem tokens, sem nuvem, sem custo por uso.
- **Visual próprio**: não pode lembrar a Intelbras.
- Reaproveitar os NVRs e câmeras já instalados (mesma configuração de dispositivos).

## Ambiente atual (Defense IA)
- Servidor Defense IA existente na rede interna (HTTPS 443).
- Dispositivos acessíveis diretamente pela porta 37777 (protocolo Intelbras).
- Dispositivos são cadastrados por protocolo Intelbras (porta 37777) ou ONVIF.
- Planilha de importação do Defense IA (Guia de operação p.289-290): Categoria*, Tipo*, Protocolo*,
  Modo de adição*, Nome, Endereço IP/Domínio/ID registro/NS*, Porta*, Organização, IP do servidor,
  Usuário*, Senha*, Rede de trabalho*. O PP Security vai importar essa mesma planilha.

## Arquitetura
- Cliente-servidor, ambos em Windows.
- **Servidor** (serviço Windows): recebe vídeo via RTSP, grava, roda IA, aplica regras de evento, banco de dados.
- **Cliente desktop**: Python + PySide6 (Qt), design próprio.
- Pode haver servidores auxiliares para dividir a IA quando houver muitas câmeras.

## IA (somente modelos com licença livre para uso comercial)
| Função | Modelo | Licença |
|---|---|---|
| Detecção de rosto | YuNet (OpenCV Zoo) | MIT |
| Reconhecimento facial | AuraFace-v1 (ResNet100, ArcFace) | Apache 2.0 |
| Facial (padrão desde 13/11/2026, exceção decidida pelo cliente) | InsightFace buffalo_l: SCRFD-10G + ArcFace R50 | Só pesquisa não comercial (ver "Facial — modelo buffalo_l") |
| Detecção de veículo/placa | RF-DETR (tamanhos Nano–Large) | Apache 2.0 |
| Pessoas e veículos (perímetro, contagem, mapa de calor, cor, estacionamento) | RF-DETR Small COCO, int8, 512 (padrão); Nano/Medium/Large opcionais; YOLOX-s de reserva | Apache 2.0 |
| Leitura dos caracteres | fast-plate-ocr (modelo global) | MIT (código) — conferir licença dos pesos |

Evitar: InsightFace (pesos não comerciais), Ultralytics YOLO (AGPL) e modelos derivados deles.
Técnicas: rastreamento entre quadros, escolha do melhor quadro do rosto, votação de leitura de placa,
validação Mercosul (`ABC1D23`) e antiga (`ABC1234`). Camada de modelos substituível.
Pendente: medir acerto real com imagens das câmeras da empresa.

## Visual
- Sem verde Intelbras, sem blocos coloridos grandes.
- Grafite escuro + destaque âmbar (tema claro opcional), navegação lateral fina,
  painéis encaixáveis, busca rápida (Ctrl+K), tela inicial com a situação do sistema.
- Acabamento "premium" (12/11/2026): fundo em camadas (grafite quase preto → superfícies
  levemente mais claras), fonte Segoe UI Variable, ícones Segoe Fluent (Windows 11, cai para MDL2
  no 10), selo âmbar com degradê como marca, itens da barra lateral em "pílula", avatar do usuário,
  cartões com ícone colorido, abas sublinhadas, tabelas sem grade, controle segmentado no mosaico.
  Tudo em `ppsecurity/ui/theme.py` + ícones SVG em `ppsecurity/ui/assets/`.
- Os códigos dos ícones ficam escritos como `\uXXXX` no theme.py (caracteres invisíveis somem fácil).
- Visual "vidro" (12/11/2026, pedido do cliente: meio escuro, glassmorphism, ícones com hover,
  nada de tudo preto) substitui o grafite: fundo noite azul-ardósia com luzes difusas (âmbar e
  índigo) desenhado por `theme.Backdrop`; painéis de branco translúcido com borda de cima mais
  clara; botões ganham ícone automático pelo texto (`theme.ButtonIcons`), que fica âmbar no hover.
  Seguindo a skill frontend-design: sem rótulos em CAIXA ALTA, sem "·" juntando dados, tela
  inicial com painel de saúde (frase + barra online/offline) no lugar de 5 cartões iguais.
  Contraste medido nos pixels reais: texto secundário ≥ 5:1 em todas as camadas. Ver `DESIGN.md`.
- Navegação por abas (12/11/2026, pedido do cliente): a barra lateral saiu. A tela inicial mostra
  todas as funções em ícones (grupos Monitorar / Inteligência / Gestão, lista em
  `ppsecurity/ui/catalog.py`); cada função abre numa aba como no navegador
  (`ppsecurity/ui/workspace.py`). Ao vivo e Reprodução abrem quantas abas quiser; as demais são
  únicas. Puxar a aba para fora vira janela solta; arrastar de volta (ou botão direito) devolve.
  Atalhos: Ctrl+T início, Ctrl+W fecha aba, Ctrl+Tab troca, Ctrl+K busca.
- Fotos de cadastro (rosto, veículo/placa, fardamento, busca por foto) passam por uma janela de
  recorte antes de concluir (`ppsecurity/ui/crop.py`). Na foto do veículo a placa é lida sozinha.
- O nome "Defense IA" não aparece mais na interface ("Importar planilha").

## Funções (espelhando o Defense IA, em etapas)
1. Núcleo: dispositivos (manual, busca ONVIF, importação da planilha), ao vivo (1–64 janelas, views, ronda, PTZ), gravação e reprodução.
2. IA: facial (pessoas, grupos de comparação com cor, lista de bloqueio/VIP), placas (grupos Visão geral/VIP/Lista negra/Alto risco).
3. Eventos: regra em 5 etapas, prioridade Alta/Média/Baixa, ações vinculadas, fluxo Reivindicar → Processar.
4. Busca forense: por foto, por características, por placa; casos/ocorrências.
5. Gestão: saúde, relatórios, mapas, backup, usuários/funções/permissões, registros de operação.
6. Extras: estacionamento, contagem de pessoas, mapa de calor, video wall.

## Andamento
- Etapa 1 escrita (11/11/2026): dispositivos (manual, ONVIF, busca na rede, importação da planilha),
  organizações, online/offline, ao vivo 1–64 janelas com troca HD/SD, ampliar, capturas,
  câmera de teste (arquivo/webcam), busca rápida Ctrl+K, tela inicial.
- Etapa 2 escrita (11/11/2026): gravação contínua por canal (ffmpeg copiando o vídeo, trechos
  de 5 min em .mkv, pasta/retenção/espaço mínimo configuráveis, limpeza automática, reinício se
  a câmera cair), reprodução (calendário com dias gravados, linha do tempo com zoom, pausa,
  ±30 s, quadro a quadro, 1/8x–16x, captura, exportação MP4).
- Etapa 3 escrita (11/11/2026) — IA local em qualquer câmera:
  - Facial: YuNet + AuraFace (ou SFace se o AuraFace faltar); pessoas, grupos com cor/alarme/
    prioridade, várias fotos por pessoa, reconhecimentos recentes; rostos desconhecidos só são
    guardados se a opção LGPD for ligada.
  - Placas: fast-alpr (detector + OCR global) + correção/validação Mercosul e antiga + votação
    entre quadros; veículos e grupos (Visão geral, VIP, Lista negra, Alto risco), importação de
    lista .txt/.csv. **Licença dos pesos do detector do fast-alpr a revisar antes da venda**
    (plano: treinar detector próprio RF-DETR com placas brasileiras).
  - Perímetro: linha virtual (sentido A→B/B→A/ambos) e área (com tempo de permanência), alvo
    pessoas/veículos (YOLOX-s, Apache-2.0; trocado por RF-DETR Small em 13/11/2026, ver
    "Detector de pessoas e veículos").
  - Contagem de pessoas: linha com sentido de entrada; ignora animais, criança de colo
    (pessoa pequena "dentro" de um adulto) e fardamento (cor do tronco vs fotos cadastradas,
    rigor ajustável); painel do dia, ontem e 7 dias com gráfico por hora.
  - Eventos: alarme sonoro, prioridade, Assumir → comentário → Tratado, ver ao vivo/gravação;
    evento automático quando um dispositivo fica offline.
  - Investigação: placa (parcial/várias), pessoa por nome ou por foto, exportação CSV.
- Etapa 4 escrita (12/11/2026):
  - Usuários: login na abertura (primeiro acesso cria o administrador), senha com PBKDF2,
    bloqueio de 5 min após 5 erros, troca obrigatória de senha, funções Administrador /
    Operador / Visualizador (telas escondidas conforme a função), "Trocar usuário" pelo avatar.
  - Registro de operações: login/saída, usuários, eventos assumidos/tratados, exportações e
    consultas faciais (LGPD). Tela "Usuários e permissões".
  - PTZ por ONVIF no ao vivo (setas, zoom, velocidade, posições salvas) na janela selecionada;
    aparelhos Intelbras usam a "Porta ONVIF (PTZ)" do cadastro (padrão 80).
- Etapa 5 escrita (12/11/2026):
  - Gravação por agenda (grade semanal) e por evento (trechos de 10 s; ficam só os de X s antes
    a Y s depois de cada alarme, tabela `record_keep`).
  - Regras de alarme com ações vinculadas: gravar outras câmeras, abrir no ao vivo, alerta na
    tela (empilhado, alta prioridade fica até dispensar) e mover PTZ para posição salva.
  - Ao vivo: visualizações salvas, ronda e video wall (janela cheia em outro monitor).
  - Reprodução sincronizada de 1, 4 ou 9 canais (relógio mestre único).
  - Mapas (planta com câmeras, piscam no alarme), relatórios (PDF/CSV), backup/restauração
    (automático diário; restauração aplicada na próxima abertura), estacionamento (ocupação por
    placas de entrada/saída, alarme de lotado), mapa de calor, busca por cor de roupa/veículo e
    ocorrências (casos com itens e exportação).
  - Licenciamento (ver abaixo).
  - Antes de abrir um vídeo o programa testa a porta da câmera (2 s): o OpenCV abre um vídeo por
    vez, e uma câmera desligada travaria as outras janelas.
- Testes automáticos: `testar.bat` — 77 testes passando (12/11/2026).
- Executável: `empacotar\gerar_exe.bat` gera `empacotar\dist\PP Security\PP Security.exe`
  (PyInstaller, pasta com modelos de IA, ~750 MB). Com o Inno Setup 6 instalado gera também o
  instalador (`empacotar\instalador.iss`). No .exe os dados ficam em `C:\ProgramData\PP Security`.
  `PP Security.exe --autoteste` confere ffmpeg, IA, ONVIF, modelos, banco e telas e grava
  `logs\autoteste.txt`; erros inesperados vão para `logs\erros.log`.
- Rodada 2, primeira onda (12/11/2026):
  - Mosaico comum (`ui/mosaic.py`): árvore NVR > câmeras (renomear com F2), "Minhas pastas" com
    "+", data e hora no canto do vídeo, borda vermelha piscando no alarme até clicar na câmera,
    botão "Desligar alarme sonoro" (`ui/alarm_bus.py`), botão "Reproduzir" em cada câmera.
  - Janela solta de reprodução e exportação de vídeo MP4 com prévia (`ui/playback_window.py`,
    `video/export.py`).
  - Perfis: só Supervisão e Operacional (antigos migram sozinhos). Exportar vídeo/imagem/ocorrência
    pelo operacional pede a senha de um supervisor (`ui/authorize.py`).
  - "Configuração" (engrenagem) reúne dispositivos, gravação, regras de alarme, usuários, backup,
    licença, sincronizar data e hora (ONVIF, a cada 24 h) e armazenamento; sempre pede a senha
    da supervisão e tranca ao fechar a aba ou trocar de usuário.
  - Dias de gravação por NVR, com taxa medida e estimativa de quantos dias cabem no disco.
  - Testes: 111 passando.
- Rodada 2, segunda onda (12/11/2026):
  - Facial, placas, estacionamento, mapa de calor, contagem e perímetro usam o mosaico comum,
    com painel lateral da câmera selecionada (`ui/function_panel.py`).
  - Faixa de capturas (`ui/capture_strip.py`) sob 1 câmera: 6 rostos/placas; some com 2+.
    Histórico de rostos e de placas com filtros e cadastro a partir da captura.
  - Gênero e faixa etária (Criança/Jovem/Adulto/Idoso) com os modelos Cydral CC0
    (`ai/age_gender.py`); validado só em 2 fotos de homens adultos — conferir em campo.
  - Grupo "Colaboradores" removido (migração automática).
  - Contagem: perfis "Quem não contar" por roupa (cima/baixo, cores, listrado/liso), modo
    teste ao vivo, áreas ignoradas, não contar de novo em N min, tamanho/tempo mínimos,
    horário por contador, relatório por hora com exportação CSV/XLSX (sem senha: só números),
    rastreador ByteTrack (`ai/tracker.py`).
  - Testes: 162 passando.
- Diagnóstico de DLL (12/11/2026): se o Qt não carregar, `empacotar/diagnostico_dll.py` diz qual
  DLL falta e grava `C:\ProgramData\PP Security\logs\diagnostico.txt`. O instalador apaga
  `{app}\_internal` antes de copiar a versão nova. O PC das câmeras é Windows 10 1511 (build 10586).
  Qualquer Qt 6 usa funções do user32/kernel32 que só existem a partir do 1703 (build 15063):
  SetProcessDpiAwarenessContext, GetDpiForWindow, SystemParametersInfoForDpi, SetThreadDescription.
  Cliente escolheu adaptar o programa. Solução: "ponte" (`empacotar/ponte`): ppuser.dll e
  ppkernel.dll (C, compiladas com Zig: `pip install ziglang`, `gerar_ponte.py`) exportam todas as
  funções do user32/kernel32; cada uma pula para a verdadeira ou, se faltar, usa um equivalente
  antigo (`fallbacks.c`). `aplicar_ponte.py` (no gerar_exe.bat) troca USER32.dll/KERNEL32.dll nas
  importações dos arquivos do Qt. Teste local: `PPSEC_PONTE_SIMULAR=1` força os equivalentes.
  O diagnóstico de abertura agora também lista funções faltando (X.dll!Função).
  2ª rodada no PC 1511: faltava d3d12!D3D12SerializeVersionedRootSignature (e, nos plugins,
  uiautomationcore!UiaRaiseNotificationEvent). Pontes agora para 10 DLLs (`ponte_config.py`),
  com funções pedidas por número (ORDINALS). `aplicar_ponte.py` falha a geração se o Qt pedir
  nome/número que a ponte não exporta.
- Compatibilidade (12/11/2026): o .exe tem que abrir em qualquer Windows 10/11 64 bits. O PySide6
  6.10+ exige `icuuc.dll` (só Windows 10 1703+) e quebrou no PC das câmeras; fixado em 6.9.3.
  `empacotar\conferir_windows10.py` roda no `gerar_exe.bat` e barra o pacote se algo exigir
  DLL que não existe no Windows 10 original. Ao abrir, o programa avisa em português se faltar
  algo (inclusive edições "N" sem o Media Feature Pack).
- Não feito ainda: servidor como serviço do Windows (hoje o próprio programa grava e roda a IA),
  servidores auxiliares de IA, exportar vídeo junto da ocorrência.

## Licenciamento (discutir depois — decisões já tomadas)
- Software pago, licença **vitalícia**; o cliente pode comprar licenças adicionais depois (somam).
- Licença inicial: **60 câmeras**, das quais **2 com reconhecimento facial** e **2 com leitura de placa**.
- Licença personalizada: mínimo de 2 facial e 2 placas (detalhe a confirmar).
- **Perímetro** (linha virtual/intrusão) é **licença à parte**.
- Feito (12/11/2026): licença assinada (Ed25519, Python puro), presa ao código da máquina,
  arquivos `.ppslic` somam. Sem licença = demonstração: 4 câmeras, 1 facial, 1 placa,
  1 perímetro (decisão provisória, confirmar com o cliente). Limites conferidos ao ligar
  facial/placa/perímetro e ao cadastrar câmeras.
- Gerar licença: `python tools/gerar_licenca.py --cliente ... --codigo ... --cameras 60
  --facial 2 --placas 2`. **A chave privada fica fora do projeto**, em
  `%USERPROFILE%\PP Security - chaves de licenca\chave_privada.txt` — guardar cópia segura;
  sem ela não dá para emitir licenças.
- Entrega: PyInstaller + Inno Setup (Nuitka fica como opção para dificultar engenharia reversa).

## Perímetro
- O Defense IA tem (alarmes "cross line detection", "People/Motor cross tripwire", "intrusion alarm"),
  mas depende da câmera ter a função. No PP Security vai funcionar em qualquer câmera:
  usuário desenha linha/área, escolhe sentido e alvo (pessoa/veículo), alarme sonoro + foto + gravação.

## LGPD
- "Armazenar capturas faciais sem correspondência" desligado por padrão.
- Retenção configurável, registro de quem consultou, permissão específica para dados faciais.

## Contagem de pessoas — horário (decidido em 12/11/2026)
- O horário da contagem é escolhido pelo usuário em cada contador: hora de início, hora de fim e
  dias da semana. Fora do horário não conta; o relatório por hora mostra só as horas do intervalo.
- Contador novo começa contando o dia inteiro, todos os dias, até o usuário mudar.

## LGPD — rostos não cadastrados (decidido em 12/11/2026)
- Rostos que passam nas câmeras (reconhecidos ou não), usados na faixa e no histórico, ficam
  7 dias por padrão (configurável em Banco de faces > Privacidade) e são apagados sozinhos.
- Fotos do cadastro das pessoas ficam até alguém excluir a pessoa.
- Rostos colocados numa ocorrência (Investigação) não vencem.
  Confirmado pelo cliente.

## Facial — modelo buffalo_l (decidido em 13/11/2026)
- buffalo_l adotado por decisão do cliente (13/11/2026), ciente de que a licença InsightFace é só para pesquisa não comercial; antes de vender, comprar licença comercial ou voltar ao AuraFace.
- Padrão: SCRFD-10G (detecção, entrada 640 no lado maior) + ArcFace R50 w600k (assinatura),
  similaridade mínima 0,40. Alternativa na tela (Banco de faces > Modelo de reconhecimento):
  YuNet + AuraFace. Aviso de licença em `models/LICENCA_insightface_buffalo_l.md`.
- Trocar o modelo pede a supervisão e refaz as assinaturas do cadastro a partir das fotos, em
  segundo plano (também na abertura, se preciso). A assinatura nova substitui a antiga no mesmo
  registro; fotos sem rosto achado ficam com a antiga. Só se comparam assinaturas do mesmo modelo
  (capturas antigas de outro modelo não aparecem na busca por foto).

## Placas — correção de inclinação e dados de treino (13/11/2026)
- Detector e OCR do fast-alpr rodam separados; entre eles a placa é endireitada (4 cantos da
  região clara + faixa azul do Mercosul, ou rotação pelo ângulo das linhas). O OCR lê o recorte
  original e os endireitados e fica com a melhor leitura. Em placas sintéticas inclinadas 5–25°
  com perspectiva: 80,2% → 87,8% de acerto (400 placas); placas retas não pioram (90% → 91%).
- Cada leitura guarda também o recorte justo da placa (`PlateRead.crop_path`). "Corrigir leitura"
  (histórico, lista de leituras, últimas leituras) grava `PlateLabel` e copia o recorte para
  `DATA_DIR/treino_placas/images` + `annotations.csv` (image_path,plate_text), o formato do treino
  do fast-plate-ocr. Exportar dados de treino (zip) pede a supervisão.
- Gerador de placas sintéticas: `tools/gerar_placas_sinteticas.py`. A fonte oficial (FE-Schrift)
  não é livre; usamos Liberation Sans Narrow Bold (OFL) e DejaVu Sans Condensed Bold, com as
  fontes Hershey do OpenCV como reserva. Ainda não treinamos nenhum modelo.

## Detector de pessoas e veículos — RF-DETR (13/11/2026)
- Pedido do cliente: RF-DETR + ByteTrack. Modelo: RF-DETR (Roboflow), pesos COCO, Apache 2.0
  (<https://github.com/roboflow/rf-detr>, pacote `rfdetr` 1.12.1). Só Nano, Small, Medium e Large
  são Apache 2.0; XL, 2XL, Atto, Femto e Pico são "Roboflow PML 1.0" (autohospedagem comercial
  paga) e não são usados. Aviso em `models/LICENCA_rfdetr.md`.
- Configuração `object_model`: `rfdetr-large` (padrão desde 13/11/2026, pedido do cliente: "o
  mais preciso"), `rfdetr-medium`, `rfdetr-small`, `rfdetr-nano`, `yolox-s`. Sem o arquivo
  escolhido, usa o mais preciso que houver; por último o YOLOX-s. A supervisão troca em
  Configuração > Inteligência artificial (a análise das câmeras recomeça).
  Small e Large vão em `models/` (exportados com `rfdetr` e quantizados em int8, 36 e 39 MB);
  Nano e Medium são baixados pelo `instalar.bat` (onnx-community, float32). ByteTrack próprio
  (`ai/tracker.py`), sem o pacote supervision.
- Notas do ByteTrack por modelo: RF-DETR rastro novo ≥ 0,35, continuação ≥ 0,15; YOLOX-s 0,45 / 0,15.
- Medido neste PC (Ryzen 7 5800X3D, onnxruntime CPU), MOT17 02/04/09 (56 quadros 1080p, 1257
  pessoas): YOLOX-s 51 ms/quadro (237 ms num núcleo), AP50 0,723, AP30 0,819, AP50 noite 0,606.
  RF-DETR Small int8 81 ms (372 ms num núcleo), AP50 0,719, AP30 0,854, noite 0,679.
  Large int8 ~200 ms (859 ms num núcleo), AP50 0,754. De dia o ganho é pequeno; o ganho real é à
  noite/IR e em pessoas meio encobertas. Large não cabe em várias câmeras sem placa de vídeo.

## Edição sem licença (13/11/2026)
- `empacotar\gerar_exe.bat sem_licenca` gera `PP_Security_Instalador_<versão>_SEM_LICENCA.exe`:
  o spec grava `ppsec_edicao.py` (`SEM_LICENCA = True`) dentro do pacote e `license.limits()`
  devolve tudo liberado (9999). O build normal grava `False`; rodando do código-fonte também é
  `False`. Não é um arquivo solto: não dá para liberar uma instalação normal copiando algo.

## Contagem com PC lento / câmera de cima (13/11/2026)
- Campo: linha desenhada numa câmera de teto e nada contado. Causa: com o RF-DETR Large o PC
  analisa poucos quadros/s; entre dois quadros a pessoa andava mais que o próprio corpo, as
  caixas não se sobrepunham e o rastro virava outro número (nunca "cruzava"). Simulação: acima de
  ~0,8 corpo por quadro a contagem caía a zero.
- ByteTrack ganhou 3ª rodada: liga rastro visto há ≤ 1 quadro à detecção forte de centro mais
  perto (até 2,5 tamanhos da pessoa, tamanho parecido, sem inverter o sentido em que andava).
  Contagem aceita a travessia num quadro só se já passou 60% da altura da pessoa além da linha.
  Agora: 10/10 até ~1,1 corpo por quadro, 8/10 a 1,6, 6/10 a 2,2. Cenas antigas iguais.
- Na foto do cliente (câmera de cima): RF-DETR Large achou 4 e 3 pessoas; Small 4 e 0;
  YOLOX-s 0 e 0. Para câmera de teto o Large é o certo.
- O status da câmera avisa "Analisando devagar (x quadros/s)" abaixo de 2,5 quadros/s.

## Memória e vídeo (13/11/2026)
- onnxruntime sem reserva de memória (`models.session_options()`, `enable_cpu_mem_arena=False`):
  RF-DETR Large +584 MB → +49 MB, ~14% mais lento (192 → 219 ms). Vale para detector e facial.
- Janelas de vídeo: no máximo 15 quadros/s na tela (`DISPLAY_FPS`) e nada desenhado em aba
  escondida (continua lendo; IA, foto e modo teste usam o último quadro).
- PC do cliente: i3-2100 (2 núcleos, sem AVX2), sem placa de vídeo. Aqui, com 2 threads: Large
  468 ms, Small 201 ms, YOLOX-s 128 ms; no i3 deve ser umas 3–5x mais lento. Large não serve lá.

## Modo leve da contagem — tudo pelo software (13/11/2026)
- Decisão do cliente: toda a IA no nosso programa (não usar contagem da câmera/NVR), mesmo no
  i3-2100 sem placa de vídeo.
- Detector "Automático" (padrão, `objects.AUTO`): na primeira análise mede o RF-DETR Small num
  quadro 720p; ≤ 110 ms usa o Large, senão o Small. A supervisão pode fixar um modelo.
- Câmera só com contagem: o detector recebe só a faixa em volta das linhas (linha ± 30% do lado
  menor do quadro, faixa no máximo 3:1). Nas fotos do cliente, Small na faixa achou o mesmo que o
  Large (cont1 5/5, cont2 2/2); no quadro inteiro o Small achava 4 e 0.
- Sem movimento na faixa (diferença em imagem de 160 px), o detector descansa; roda de novo com
  movimento ou a cada 3 s.
- PC com até 4 threads (`config.WEAK_PC`): mosaico com 2+ janelas já abre o fluxo secundário.

## 36 câmeras no i3 — imagem secundária pelo NVR (13/11/2026)
- Medido (mosaico 6x6, 36 câmeras 704x480 a 25 quadros/s, CPU do processo): 30 quadros/s na
  tela ~120% de um núcleo; limitando a tela ~80%. O resto é decodificar. Limitar threads do
  FFmpeg não ajudou ao vivo; D3D11 gastou mais processador. Decodificar só imagens-chave (PyAV)
  cairia a ~10%, mas o cliente recusou (deixa de ver ao vivo).
- Tela: quadros/s por tamanho de mosaico (`display_fps_for`: 15 até 4 janelas, 12 até 9, 8 até
  16, 6 acima). Conversão de cor só dos quadros mostrados (grab sempre, retrieve quando usa).
  Aba escondida há mais de 15 s fecha a câmera e reabre ao aparecer. A IA converte só os quadros
  que analisa.
- Pedido do cliente: mudar a resolução — todas de uma vez ou por NVR. Configuração > Imagem das
  câmeras (`devices/nvr_encode.py`): lê e muda `Encode[i].ExtraFormat[0].Video` (Width, Height,
  FPS, BitRate) pelo configManager.cgi do NVR Intelbras/Dahua. Opções: Leve 352×240 10 q/s,
  Média 704×480 15 q/s. Guarda a imagem anterior (setting `substream_original`) para "Voltar ao
  original". Por padrão não muda câmeras com IA ligada. Não testado num NVR real ainda.

## Contagem precisa no i3 e facial no PC lento (13/11/2026)
- Vídeo do campo (contagem.mp4): "analisando devagar (1,2 quadros/s)" e "não contados por
  motivo: criança de colo (2)". Vista de cima, o detector dava a caixa do corpo e outra menor
  (cabeça/ombros) dentro dela; a de dentro virava "criança de colo". Agora `drop_nested` tira
  caixas ≥75% dentro de outra da mesma classe com nota maior.
- Teste com a cena do cliente (fundo cont2, pessoas reais vistas de cima recortadas da cont1,
  10 entrando por cena x 3 cenas = 36, linha a 0,27 da altura como no cliente; script no
  scratchpad `teste_10_pessoas.py`). O que entrou, em ordem:
  ponto da pessoa = centro da caixa quando ela é quase quadrada (vista de cima), escolhido uma
  vez por rastro; rastro acaba por tempo (1 s), não por 6 quadros (no i3 eram 5 s e o rastro
  velho pegava quem chegava); "pulo" do rastro limitado (parado 1 corpo, novo 2, andando 2,5);
  pessoa achada logo depois da linha e se afastando conta como travessia (veio do outro lado);
  modelo RF-DETR Small com entrada 320 (2,6x mais rápido) escolhido pelo automático quando o
  Small 512 passa de 300 ms (i3).
  Resultado no ritmo do i3: 17/36 → 34/36, nenhuma saída falsa. PC bom (Large): 36/36.
- Tentado e descartado: seguir as pessoas por fluxo óptico entre detecções (intercalado e em
  paralelo) — piorou nos testes (a pessoa nova nascia já depois da linha).
- Facial (facial.mp4): no i3 o desconhecido só ia para a faixa depois de 12 quadros (~12 s) ou ao
  sair. Agora 1,5 s de relógio; o rastro do rosto acaba em ~1 s. Rostos de 44 px (era 60) e
  menos nítidos (20, era 35) já são comparados (câmera alta). Similaridade mínima nunca abaixo
  de 20% (o cliente pôs 1%). O painel diz quantas pessoas do cadastro estão prontas para o
  modelo em uso (no vídeo: 0 reconhecidos mesmo com 1% => provavelmente nenhuma pronta).
- Campo (13/11, depois): "2 pessoas próximas contam 1". No teste, o Small 320 junta duas pessoas
  encostadas numa caixa só (~180 px, uma pessoa ~100 px). `_split_merged`: aprende o tamanho
  típico de uma pessoa na câmera e divide ao comprido a caixa com lado maior ≥ 1,7x e menor
  ≤ 1,35x esse tamanho. Pares (teste com recortes sobrepostos, imperfeito): 15/24 → 18/24 no
  Small 320; o teste principal segue 34/36 (i3) e 36/36 (Large). Faixa mais estreita ao longo da
  linha foi testada e descartada (o Small 320 passou a contar a mais: 41/36).
- Campo: trocar de aba deixava câmeras em "Conectando…" — eu fechava as câmeras de aba escondida
  depois de 15 s e, ao voltar, o OpenCV reabria uma por vez. Não fecha mais (só não desenha).
- Campo (cont3.mp4, câmera de lado no Canal 1, linha em pé de cima a baixo): ~7 pessoas
  entraram em 27 s e o programa contou 1. Reproduzido rodando o programa no vídeo: Small 512 no
  ritmo de PC lento (~0,7 s) conta 1; Small 320 conta 5–6; Large 9. A medição do automático é
  feita na abertura, com o PC folgado, e escolheu o Small 512. Agora o automático também mede
  durante o uso: detecção média > 0,40 s → passa para o mais leve (`objects.lighter_auto`).
  Simulado no cont3 começando no Small 512: trocou sozinho e contou 7.
- A linha do Canal 1 vai até o alto da imagem, onde passa um corredor ao fundo: quem anda lá
  também cruza a linha. Recomendado ao cliente encurtar a linha para a área da entrada.
- Cliente passou a usar a câmera de teto (mais precisa) com o Small rápido. "Quem não contar"
  por roupa de cima não funcionava nela: a região "de cima" (17–50% da altura da caixa) vista
  de cima é a cabeça/cabelo, e roupa só era lida com 60 px de altura. Agora, caixa quase
  quadrada (vista de cima): roupa de cima = os dois lados da cabeça (ombros), sem roupa de baixo;
  lida a partir de 36 px (lado maior). Fotos de perfil antigas tiradas dessa câmera são
  relidas uma vez (`redescribe_overhead_samples`).
- Opção "Criança de colo" removida (pedido do cliente). O motivo continua só para exibir
  registros antigos; a coluna `ignore_carried` fica no banco sem uso.

## Perfil "Quem não contar": cliente confundido com o uniforme (13/11/2026)

Campo: o perfil reconhecia o uniforme, mas também clientes sem nada a ver, mesmo mudando o rigor.
Medido no vídeo cont3 (20 pessoas, cada uma como perfil contra as outras 19): com rigor 50%,
200 de 380 pares de pessoas diferentes eram "a mesma roupa"; mesmo com 100% ainda havia 17.
Duas causas:

- **Fundo dentro do recorte.** Na câmera de cima os ombros ficam rodeados de piso; o piso
  igual para todos dominava o histograma. Agora `appearance.background_colors` pega as cores do
  anel em volta da caixa (ou dos 4 cantos, em foto já recortada) e `describe_region` descarta
  os pixels a menos de ΔE 18 delas (se sobrar menos de 25%, usa tudo: roupa da cor do chão).
- **Nota achatada.** Histograma pela distância de Bhattacharyya (~0,7 para quaisquer roupas),
  claridade quase igual em todos e textura "liso = liso" dando 20% de graça. Agora:
  `(0,6 x hist² + 0,4 x cores dominantes [ΔE mais exigente]) x textura`, em que a textura só tira
  nota (na vista de cima ela nem conta: os dois ombros lado a lado parecem "listrado").

Resultado no mesmo teste com rigor 50%: 42/380 confundidos, entre eles as duas pessoas de camisa
vermelha, que são de fato a mesma roupa. A mesma roupa tira ~0,8–0,9 e as diferentes ~0,5. As
fotos de perfil já guardadas são descritas de novo uma vez (setting `samples_bg_v2`), e as fotos
novas tiradas da câmera são descritas na imagem inteira, para ter o anel.

## Cordão do crachá no perfil "Quem não contar" (14/11/2026)

Os funcionários usam camisa escura (como muitos clientes) e cordão vermelho vivo. Na câmera de cima
o crachá fica escondido, mas o cordão aparece como uma faixa fina em volta do pescoço e no peito.

- `appearance.cord_colors`: na região da pessoa, em resolução real (no máximo 160 px de largura,
  reduzida por vizinho mais próximo para não diluir a linha), conta pixels de cor viva (S ≥ 120,
  V ≥ 70) por cor e descarta as cores do fundo. Para ser cordão: no mínimo 6 px e 0,4% da região,
  no máximo 15% (acima disso é a roupa), e linha fina: no máximo 40% da cor sobrevive a uma abertura
  com quadrado de 6% da largura (logo, sacola ou placa ao fundo sobrevivem).
- Perfil com `cord_color`: com fotos/cor, não conta só quem tem a roupa (maioria dos quadros) **e**
  o cordão em pelo menos 1 de cada 4 quadros (ele some quando a pessoa vira). Sem fotos, basta o
  cordão.
- No cont3 (20 pessoas, loja com placas vermelhas), com S ≥ 90 e sem o teste de linha fina, 12
  pessoas tinham "cordão" em algum quadro. Com S ≥ 120 e linha fina, sobraram só as duas camisas do
  Barcelona (listras vermelhas finas). Por isso o modo recomendado é roupa **e** cordão.
- A contagem usa o fluxo secundário, onde o cordão some. Com algum perfil ativo usando cordão, as
  câmeras que excluem perfis passam a ser analisadas pelo fluxo principal (`cord_in_use`).
- Não validado em vídeo real: o vídeo do campo foi filmado da tela com celular, ficou azulado e
  o vermelho do cordão virou rosa apagado (S ~65). É preciso um vídeo exportado direto da câmera.

## CPU perto de 100% no i7-8700 (14/11/2026)
Campo: i7-8700 com várias câmeras, CPU quase 100% e pessoas sem contar; mesmo no Small rápido a
CPU continuava alta.
- **Sem espera ocupada no onnxruntime** (`models.session_options`, idade/gênero): por padrão as
  threads da IA ficam girando entre um quadro e outro. Medido (Small rápido, 6 quadros/s): 1
  câmera 18% -> 8% do PC; 4 câmeras 47% -> 31%; cada detecção ~10% mais lenta.
- **Automático conta as câmeras**: o Small é medido uma vez (PC folgado) e a medição é
  multiplicada pelo número de câmeras com IA (rosto conta como mais uma). Trocar o número de
  câmeras escolhe de novo sem medir; as análises abertas pegam o novo modelo na próxima detecção.
- **Troca para o mais leve com 0,25 s por detecção** (era 0,40 s): segura ~4 quadros/s.
- Decodificar o vídeo custa pouco (1080p: ~1,3% do PC por câmera neste PC de 16 threads).

## Tela ao vivo pesada sem IA (14/11/2026)
Campo: i7-8700 com ~60% de CPU com todas as IAs desligadas.
- **Fluxo secundário deduzido do principal** (`urls.guess_sub_url`): câmera cadastrada só com o
  endereço principal (RTSP manual) abria o principal no mosaico. Agora troca `subtype=0`->`1`
  (Intelbras/Dahua), `/Streaming/Channels/X01`->`X02` e `/h264/chN/main`->`sub` (Hikvision).
  A etiqueta da janela mostra HD quando não há secundário.
- **Um vídeo por câmera** (`stream.acquire/release`): abas, mosaicos e parede de vídeo com a mesma
  câmera dividem o mesmo leitor (antes cada janela decodificava o seu e abas escondidas não
  param). Vale o pedido da janela mais exigente na tela; o último a largar fecha o vídeo.

## Pessoa impressa no totem contando (con4, 14/11/2026)
Vídeo con4 (câmera da entrada, canal 1): em 160 s, +24 entradas e +14 "quem não
contar". Entre 47 s e 52 s ninguém passou e o "não contados" subiu: a linha atravessa o totem
com a foto de uma pessoa; a caixa dela ora pega o corpo todo, ora só a metade de cima, e os pés
"pulam" a linha. Agora a travessia exige que a caixa inteira ande (as duas bordas no mesmo
sentido, `counting.moved`, `STILL_OF_HEIGHT=0.15` da altura); borda cortada na beira da imagem
não vale (pessoa perto da câmera com os pés fora continua contando).
Os outros descartes do vídeo eram o funcionário de camisa preta com cordão vermelho mexendo nas
cestas em cima da linha (certo). O Modo teste roda o detector na imagem principal 1x/s à parte
(as etiquetas chegam ~1 s atrasadas) e soma CPU: desligar fora do ajuste.
