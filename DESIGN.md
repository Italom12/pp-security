---
version: alpha
name: PP Security
description: >
  Sistema visual do PP Security (VMS desktop em PySide6). Noite azul-ardósia com luzes
  difusas, painéis de vidro translúcido e um único destaque âmbar. Fonte da verdade no código:
  ppsecurity/ui/theme.py (as cores de superfície aqui são o equivalente sólido do vidro).
colors:
  primary: "#f5a524"
  primary-hover: "#ffbd4a"
  on-primary: "#1d1405"
  primary-container: "#3a2e1a"
  background: "#111723"
  surface: "#19202d"
  surface-2: "#1f2735"
  surface-3: "#283143"
  border: "#2e3749"
  border-soft: "#242c3b"
  video: "#0a0e16"
  text: "#edf1f7"
  text-secondary: "#b8c1d0"
  muted: "#a0abbd"
  faint: "#5f6a7d"
  success: "#3ddc97"
  danger: "#ff6b6b"
  info: "#6ea8fe"
typography:
  display-lg:
    fontFamily: Segoe UI Variable Display
    fontSize: 26px
    fontWeight: 600
    lineHeight: 1.25
  stat-value:
    fontFamily: Segoe UI Variable Display
    fontSize: 30px
    fontWeight: 600
    lineHeight: 1.1
  title-md:
    fontFamily: Segoe UI Variable Display
    fontSize: 15px
    fontWeight: 600
    lineHeight: 1.3
  body-md:
    fontFamily: Segoe UI Variable Text
    fontSize: 13px
    fontWeight: 400
    lineHeight: 1.45
  body-sm:
    fontFamily: Segoe UI Variable Text
    fontSize: 12px
    fontWeight: 400
    lineHeight: 1.4
  label:
    fontFamily: Segoe UI Variable Text
    fontSize: 12px
    fontWeight: 500
    lineHeight: 1.3
rounded:
  xs: 4px
  sm: 6px
  md: 8px
  lg: 10px
  xl: 12px
  xxl: 14px
  full: 18px
spacing:
  xs: 4px
  sm: 8px
  md: 12px
  lg: 16px
  xl: 24px
  xxl: 32px
components:
  page:
    backgroundColor: "{colors.background}"
    textColor: "{colors.text}"
  page-subtitle:
    backgroundColor: "{colors.background}"
    textColor: "{colors.muted}"
    typography: "{typography.body-md}"
  card:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text}"
    rounded: "{rounded.xxl}"
    padding: 18px
  card-label:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.muted}"
    typography: "{typography.label}"
  stat-value-ok:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.success}"
    typography: "{typography.stat-value}"
  stat-value-danger:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.danger}"
    typography: "{typography.stat-value}"
  stat-value-info:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.info}"
    typography: "{typography.stat-value}"
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    rounded: "{rounded.md}"
    height: 32px
    padding: 0 14px
  button-primary-hover:
    backgroundColor: "{colors.primary-hover}"
    textColor: "{colors.on-primary}"
  button-secondary:
    backgroundColor: "{colors.surface-2}"
    textColor: "{colors.text}"
    rounded: "{rounded.md}"
    height: 32px
  button-secondary-hover:
    backgroundColor: "{colors.surface-3}"
    textColor: "{colors.text}"
  button-danger:
    backgroundColor: "{colors.surface-2}"
    textColor: "{colors.danger}"
    rounded: "{rounded.md}"
  input:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text}"
    rounded: "{rounded.md}"
    height: 32px
  input-placeholder:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.muted}"
  nav-rail:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.muted}"
  nav-item-active:
    backgroundColor: "{colors.primary-container}"
    textColor: "{colors.primary}"
    rounded: "{rounded.lg}"
    size: 46px
  table-header:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.muted}"
    typography: "{typography.label}"
  list-secondary-text:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text-secondary}"
  tooltip:
    backgroundColor: "{colors.surface-3}"
    textColor: "{colors.text}"
    rounded: "{rounded.sm}"
  video-tile:
    backgroundColor: "{colors.video}"
    textColor: "{colors.muted}"
    rounded: "{rounded.sm}"
  video-tile-badge:
    backgroundColor: "{colors.video}"
    textColor: "{colors.primary}"
    rounded: "{rounded.xs}"
  divider:
    backgroundColor: "{colors.border}"
  divider-soft:
    backgroundColor: "{colors.border-soft}"
  disabled-control:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.faint}"
---

## Overview

PP Security é um sistema de videomonitoramento usado por operadores durante horas seguidas, em
salas escuras. O visual é **escuro mas não preto**: noite azul-ardósia com luzes difusas (âmbar no
alto à esquerda, índigo embaixo à direita), painéis de vidro translúcido, um único destaque âmbar e
cores de estado reservadas para o que exige atenção. Não pode lembrar a
Intelbras (sem verde, sem blocos coloridos grandes, sem abas de navegador).

## Colors

- **Vidro:** painéis são branco translúcido (5–7% de opacidade) sobre o fundo com luzes, com
  borda de cima mais clara simulando o reflexo. `surface`…`surface-3` são o equivalente sólido,
  usado no que é desenhado à mão (linha do tempo, gráficos).
- **Âmbar (`primary`)** é o único destaque: item ativo, botão principal, foco, seleção.
  Nunca usar como fundo de áreas grandes.
- **Estado:** `success` (online), `danger` (offline, prioridade alta), `primary` (prioridade
  média), `info` (prioridade baixa, canais de vídeo).
- **`faint`** só para controles desativados (isentos de contraste WCAG); textos de apoio usam
  `muted`.

## Typography

Segoe UI Variable (já vem no Windows 11; no 10 cai para Segoe UI). `Display` para títulos e
números grandes, `Text` para o resto. Rótulos e cabeçalhos em texto normal (`label`), sem caixa
alta: a hierarquia vem do peso e da cor, não de maiúsculas.

## Layout

Barra lateral de 72 px com ícones; páginas com margem de 24–32 px; espaçamento em múltiplos de
4 px (`spacing`). Ao vivo usa o espaço inteiro para o mosaico.

## Elevation & Depth

Sem sombras. Profundidade pelo vidro: cada painel deixa passar o fundo com luzes, tem um degradê
vertical sutil (mais claro em cima) e borda de 1 px com o topo mais claro. Vídeo fica sempre em
fundo opaco (`video`) para não competir com a imagem.

## Shapes

Cantos arredondados em escala: 5 px (selos), 10 px (botões, campos e janelas de vídeo),
12 px (itens da barra lateral), 14 px (listas e tabelas), 16 px (painéis de vidro). Avatar circular.

## Components

Todo botão com ação conhecida ganha ícone automaticamente (pelo texto) e o ícone fica âmbar ao
passar o mouse. Botão principal âmbar com degradê; secundário de vidro. Abas sublinhadas em âmbar;
tabelas sem grade; rótulos com maiúscula só no início (sem CAIXA ALTA). Tela inicial: um painel de
saúde com frase de situação, barra proporcional online/offline e indicadores em linha.

## Do's and Don'ts

- Faça: um único elemento âmbar de destaque por área; estados com ícone colorido + texto.
- Não faça: rótulos em CAIXA ALTA, "·" juntando informações, preto puro como fundo.
- Faça: usar os blocos do tema (`Card`, `StatCard`, `SectionTitle`, `Segmented`, `Primary`).
- Não faça: verde como cor de marca; fundos coloridos grandes; texto em `faint` que precise
  ser lido; ícones como caracteres invisíveis no código (use `\uXXXX`).
