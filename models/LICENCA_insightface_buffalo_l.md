# Licença dos modelos InsightFace buffalo_l

Arquivos nesta pasta:

| Arquivo | Origem no pacote | Função | Tamanho | SHA-256 |
|---|---|---|---|---|
| `scrfd_10g_bnkps_buffalo_l.onnx` | `det_10g.onnx` | Detecção de rostos (SCRFD-10G, 5 pontos) | 16.923.827 bytes | `5838f7fe053675b1c7a08b633df49e7af5495cee0493c7dcf6697200b85b5b91` |
| `arcface_w600k_r50_buffalo_l.onnx` | `w600k_r50.onnx` | Reconhecimento facial (ArcFace ResNet-50, WebFace600K) | 174.383.860 bytes | `4c06341c33c2ca1f86781dab0e829f88ad5b64be9fba56e56bc9ebdefc619e43` |

Fonte: pacote oficial `buffalo_l.zip` (288.621.354 bytes, SHA-256
`80ffe37d8a5940d59a7384c201a2a38d4741f2f3c51eef46ebb28218a7b0ca2f`), release "v0.7" do
repositório InsightFace: https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip
(projeto: https://github.com/deepinsight/insightface, baixado em 13/11/2026).
Os outros modelos do pacote (`genderage`, `2d106det`, `1k3d68`) não são usados nem distribuídos.

## Termos

- O código do InsightFace é MIT, mas **os modelos pré-treinados não são**. O README do projeto
  diz: "The training data containing the annotation (and the models trained with these data)
  are available for non-commercial research purposes only." Os modelos do pacote buffalo_l
  estão nessa condição: **uso só para pesquisa não comercial**.
- Para uso comercial a InsightFace oferece licença paga (contato indicado no repositório:
  `contact@insightface.ai`).

## Situação neste projeto

O cliente foi avisado de que a licença é só para pesquisa não comercial e decidiu usar o
buffalo_l mesmo assim (decisão de 13/11/2026, registrada em `docs/DECISOES.md`).
**Antes de vender ou distribuir o sistema comercialmente, é preciso comprar a licença comercial
da InsightFace ou voltar ao AuraFace** (`auraface_v1_glintr100.onnx`, Apache-2.0), que continua
disponível em Reconhecimento facial > Banco de faces > Modelo de reconhecimento.
