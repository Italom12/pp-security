"""Todas as funções do programa, como aparecem na tela inicial e nas abas."""
from dataclasses import dataclass

from . import theme
from .theme import Icon


@dataclass(frozen=True)
class Feature:
    key: str
    title: str
    glyph: str
    color: str
    text: str          # o que a função faz, em uma frase curta
    group: str
    multi: bool = False  # pode abrir em várias abas ao mesmo tempo


GROUPS = ["Monitorar", "Inteligência", "Gestão"]

FEATURES = [
    Feature("live", "Ao vivo", Icon.LIVE, theme.INFO,
            "Mosaico de 1 a 64 câmeras, PTZ e capturas.", "Monitorar", multi=True),
    Feature("playback", "Reprodução", Icon.PLAYBACK, "#a5b4fc",
            "Assistir e exportar o que foi gravado.", "Monitorar", multi=True),
    Feature("events", "Eventos e alarmes", Icon.EVENTS, theme.DANGER,
            "Assumir e tratar os alertas.", "Monitorar"),
    Feature("maps", "Mapas", "\ue707", "#5eead4",
            "Câmeras na planta do local.", "Monitorar"),
    Feature("faces", "Reconhecimento facial", Icon.FACE, "#2dd4bf",
            "Pessoas, grupos e reconhecimentos.", "Inteligência"),
    Feature("plates", "Placas e veículos", Icon.CAR, theme.ACCENT,
            "Leituras, veículos e listas.", "Inteligência"),
    Feature("perimeter", "Perímetro", Icon.PERIMETER, "#fb923c",
            "Linha virtual e área proibida.", "Inteligência"),
    Feature("counting", "Contagem de pessoas", Icon.PEOPLE, theme.OK,
            "Entradas por hora e por dia.", "Inteligência"),
    Feature("search", "Investigação", Icon.SEARCH, "#c4b5fd",
            "Buscar placa, pessoa, foto ou cor; ocorrências.", "Inteligência"),
    Feature("parking", "Estacionamento", "\ue80a", "#38bdf8",
            "Ocupação pelas placas de entrada e saída.", "Inteligência"),
    Feature("heatmap", "Mapa de calor", "\ue9ca", "#fb7185",
            "Onde as pessoas mais circulam.", "Inteligência"),
    Feature("reports", "Relatórios", "\ue9d2", "#fbbf24",
            "Resumo do período em gráfico, PDF e planilha.", "Gestão"),
    Feature("settings", "Configuração", Icon.SETTINGS, "#cbd5e1",
            "Dispositivos, gravação, usuários, hora e armazenamento. Só a supervisão.", "Gestão"),
]

# Telas que ficam dentro da Configuração (não aparecem na tela inicial)
INNER = [
    Feature("devices", "Dispositivos", Icon.DEVICES, "#93c5fd",
            "Câmeras, NVRs e organizações.", "Gestão"),
    Feature("recording", "Gravação", Icon.RECORD, "#f87171",
            "O que gravar, onde e por quanto tempo.", "Gestão"),
    Feature("alarm_rules", "Regras de alarme", "\ue945", "#f472b6",
            "O que fazer sozinho quando um alarme toca.", "Gestão"),
    Feature("users", "Usuários e permissões", Icon.USERS, "#cbd5e1",
            "Acessos e registro de operações.", "Gestão"),
    Feature("backup", "Backup e restauração", "\ue8f1", "#a5b4fc",
            "Copiar e restaurar a configuração.", "Gestão"),
    Feature("license", "Licença", Icon.LOCK, theme.ACCENT,
            "Limites contratados e código deste computador.", "Gestão"),
]

HOME = Feature("home", "Início", Icon.HOME, theme.ACCENT, "", "")
BY_KEY = {f.key: f for f in FEATURES + INNER} | {HOME.key: HOME}
