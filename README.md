<p align="center">
  <img src="ppsecurity/ui/assets/app.png" width="96" alt="Ícone do PP Security" />
</p>

<h1 align="center">PP Security</h1>

<p align="center">
  Sistema de videomonitoramento (VMS) para Windows com <b>reconhecimento facial</b>,
  <b>leitura de placas</b> e <b>contagem de pessoas</b>. A IA roda no próprio computador,
  funciona em <b>qualquer câmera</b> e não usa nuvem.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.12" />
  <img src="https://img.shields.io/badge/Qt-PySide6-41CD52?style=flat-square&logo=qt&logoColor=white" alt="PySide6" />
  <img src="https://img.shields.io/badge/OpenCV-4.10+-5C3EE8?style=flat-square&logo=opencv&logoColor=white" alt="OpenCV" />
  <img src="https://img.shields.io/badge/ONNX_Runtime-IA_local-005CED?style=flat-square&logo=onnx&logoColor=white" alt="ONNX Runtime" />
  <img src="https://img.shields.io/badge/testes-218-success?style=flat-square" alt="218 testes" />
  <img src="https://img.shields.io/badge/Windows-10%20%7C%2011-0078D6?style=flat-square&logo=windows&logoColor=white" alt="Windows 10 e 11" />
</p>

---

## O problema

Muitos VMS comerciais só fazem reconhecimento facial e leitura de placas quando a **câmera ou o NVR
já vêm com IA embarcada**, o que obriga a trocar equipamento. O PP Security reaproveita as câmeras e
os NVRs já instalados (RTSP, ONVIF e protocolo Intelbras/Dahua) e faz toda a análise no PC, com
modelos abertos rodando em ONNX Runtime, **sem custo por uso e sem enviar imagens para fora**.

<!--
## Telas

Adicione os prints em docs/prints/ e descomente:

<p align="center">
  <img src="docs/prints/inicio.png" width="49%" alt="Tela inicial" />
  <img src="docs/prints/ao-vivo.png" width="49%" alt="Mosaico ao vivo" />
  <img src="docs/prints/facial.png" width="49%" alt="Reconhecimento facial" />
  <img src="docs/prints/contagem.png" width="49%" alt="Contagem de pessoas" />
</p>

Use câmeras de teste ou rostos/placas fictícios: não publique imagens reais de pessoas (LGPD).
-->

## Funcionalidades

**Monitoramento**
- Cadastro de dispositivos manual, por busca ONVIF na rede ou por importação de planilha.
- Ao vivo de 1 a 64 janelas, troca HD/SD automática, visualizações salvas, ronda, video wall e PTZ.
- Gravação contínua, por agenda ou por evento (ffmpeg sem recodificar), com retenção e limpeza automática.
- Reprodução com linha do tempo, de 1/8x a 16x, quadro a quadro, sincronizada em 1, 4 ou 9 canais, e exportação em MP4.

**Inteligência (IA local)**
- **Facial:** detecção, reconhecimento, grupos (VIP, lista de bloqueio), gênero e faixa etária, e busca por foto.
- **Placas:** detecção e leitura com validação Mercosul (`ABC1D23`) e do padrão antigo, com votação entre quadros.
- **Contagem de pessoas:** linha com sentido, rastreamento ByteTrack, filtro de funcionários pelo uniforme e relatório por hora.
- **Perímetro:** linha virtual e área de intrusão para pessoas ou veículos.
- Mapa de calor, ocupação de estacionamento e busca por cor de roupa ou de veículo.

**Gestão**
- Regras de alarme com prioridade e ações vinculadas (gravar, abrir no ao vivo, mover PTZ, alerta na tela).
- Fluxo de ocorrências: assumir, comentar e tratar.
- Usuários com perfis, senha em PBKDF2, bloqueio por tentativas e registro de operações (LGPD).
- Mapas com câmeras, relatórios em PDF, CSV e XLSX, e backup automático.
- Licenciamento assinado com **Ed25519** e preso à máquina.

## Arquitetura

```mermaid
flowchart LR
    CAM["Câmeras e NVRs<br/>RTSP · ONVIF · Intelbras"] --> STREAM["video/<br/>leitura e captura"]
    STREAM --> REC["recording/<br/>gravação (ffmpeg)"]
    STREAM --> AI["ai/<br/>facial · placas · pessoas<br/>ONNX Runtime"]
    AI --> AN["analytics/<br/>regras · alarmes · contagem"]
    AN --> DB[("core/<br/>SQLite + SQLAlchemy")]
    REC --> DB
    DB --> UI["ui/<br/>PySide6 (Qt)"]
    AN --> UI
```

| Pasta | Responsabilidade |
|---|---|
| `ppsecurity/ai/` | Detecção e reconhecimento facial, placas, pessoas e veículos, rastreador, cores, idade e gênero |
| `ppsecurity/analytics/` | Regras de evento, alarmes, contagem, estacionamento, treino de placas |
| `ppsecurity/devices/` | RTSP Intelbras/Dahua, ONVIF, busca na rede, PTZ, hora, saúde online/offline |
| `ppsecurity/recording/` | Gravação contínua, por agenda e por evento, e gestão de armazenamento |
| `ppsecurity/video/` | Leitura de vídeo, reprodução e exportação |
| `ppsecurity/core/` | Banco de dados, autenticação, backup e proteção de senhas (DPAPI) |
| `ppsecurity/licensing/` | Licença assinada (Ed25519) e código da máquina |
| `ppsecurity/ui/` | Telas, tema próprio, mosaico, abas destacáveis, mapas e relatórios |
| `empacotar/` | Executável (PyInstaller), instalador (Inno Setup) e compatibilidade com Windows 10 antigo |
| `tests/` | 218 testes automáticos (`unittest`) |

## Modelos de IA

Os modelos **não ficam no repositório**. O `instalar.bat` baixa todos eles das fontes oficiais
(`python -m ppsecurity.ai.models`).

| Função | Modelo | Licença |
|---|---|---|
| Detecção de rosto | YuNet (OpenCV Zoo) | MIT |
| Reconhecimento facial | AuraFace-v1 (ArcFace, ResNet100) | Apache 2.0 |
| Reconhecimento facial (opcional) | InsightFace buffalo_l (SCRFD + ArcFace R50) | **Somente pesquisa não comercial** |
| Pessoas e veículos | RF-DETR (int8) e YOLOX-s | Apache 2.0 |
| Placas | fast-alpr / fast-plate-ocr | MIT (código) |
| Idade e gênero | Cydral | CC0 |

## Destaques técnicos

- **Desempenho em hardware modesto:** usa a imagem secundária do NVR para a IA, modo leve de contagem e modelos int8. Foi ajustado para dezenas de câmeras num Core i3.
- **Compatibilidade com Windows 10 antigo (build 1511):** o Qt 6 chama funções do Windows que só existem a partir do 1703. Para contornar isso, foi criada uma "ponte" de DLLs em C, compilada com Zig, que redireciona essas chamadas para equivalentes antigos.
- **Privacidade (LGPD):** rostos não cadastrados não são guardados por padrão, as consultas faciais ficam registradas e as senhas das câmeras são cifradas com DPAPI.
- **Interface própria:** tema translúcido escuro, abas que se destacam em janelas, busca rápida (Ctrl+K) e tudo em português.

## Como rodar

Requisitos: Windows 10 ou 11 (64 bits) e **Python 3.12 (64 bits)** no PATH.

```bat
instalar.bat    :: cria o .venv, instala as dependências e baixa os modelos
executar.bat    :: abre o programa
testar.bat      :: roda os testes automáticos
```

Sem câmeras, é possível testar em **Início > Câmera de teste** com qualquer vídeo `.mp4`/`.avi`, que roda
em loop como se fosse uma câmera, ou com a webcam (protocolo "Webcam (teste)").

Para gerar o executável e o instalador: `empacotar\gerar_exe.bat` (PyInstaller e Inno Setup 6).

## Documentação

- [`docs/DECISOES.md`](docs/DECISOES.md): registro das decisões técnicas e do andamento do projeto.
- [`DESIGN.md`](DESIGN.md): direção visual e tokens do tema.

## Autor

Desenvolvido por **Italo Ferreira**.

© 2026 Italo Ferreira. Todos os direitos reservados. O código está publicado apenas para consulta,
como portfólio. Os modelos de IA seguem as licenças próprias, listadas em `models/LICENCA_*.md`.
