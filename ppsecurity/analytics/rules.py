"""Regras de alarme (ações vinculadas): quando um evento combina com a regra, executa as ações.

Só lógica, sem telas. Quem chama (a janela principal) entrega um objeto "hooks" com:
    record(channel_id, when, seconds), open_live(channel_id), popup(ev),
    ptz_goto(channel_id, preset_token)
"""
import logging
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select

from ..core.db import Channel, Event, EventRule, session

log = logging.getLogger(__name__)

# Alta > Média > Baixa
PRIORITY_RANK = {"Alta": 3, "Média": 2, "Baixa": 1}

# Comandos PTZ das regras vão para uma única thread, em ordem, fora da interface.
EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="regras-ptz")


def parse_ids(csv: str) -> list[int]:
    ids: list[int] = []
    for part in (csv or "").split(","):
        part = part.strip()
        if part.isdigit() and int(part) not in ids:
            ids.append(int(part))
    return ids


def rule_matches(rule: EventRule, ev: Event) -> bool:
    if not rule.enabled:
        return False
    if rule.kind and rule.kind != ev.kind:
        return False
    if rule.channel_id is not None and rule.channel_id != ev.channel_id:
        return False
    return PRIORITY_RANK.get(ev.priority, 1) >= PRIORITY_RANK.get(rule.min_priority, 1)


def matching_rules(ev: Event, rules: list[EventRule] | None = None) -> list[EventRule]:
    """Regras ativas que combinam com o evento (thread da interface: lê o banco)."""
    if rules is None:
        rules = list(session().scalars(select(EventRule).order_by(EventRule.id)))
    return [r for r in rules if rule_matches(r, ev)]


def _channel_name(channel_id: int) -> str:
    ch = session().get(Channel, channel_id)
    return ch.name if ch is not None else f"canal {channel_id}"


def run_actions(ev: Event, hooks, rules: list[EventRule] | None = None) -> list[str]:
    """Executa as ações das regras que combinam. Devolve o que foi feito, em frases curtas.

    O alerta na tela aparece uma vez só por evento, e cada câmera é gravada uma vez (pelo
    maior tempo pedido), mesmo que várias regras combinem.
    """
    matched = matching_rules(ev, rules)
    if not matched:
        return []
    record: dict[int, int] = {}
    open_live = popup = False
    ptz: list[tuple[int, str, str]] = []
    for r in matched:
        for cid in parse_ids(r.record_channels):
            record[cid] = max(record.get(cid, 0), max(1, r.record_seconds or 0))
        open_live |= bool(r.open_live)
        popup |= bool(r.popup)
        if r.ptz_channel_id is not None and r.ptz_preset:
            key = (r.ptz_channel_id, r.ptz_preset)
            if key not in [(c, t) for c, t, _ in ptz]:
                ptz.append((*key, r.ptz_preset_name or f"posição {r.ptz_preset}"))

    done: list[str] = []

    def attempt(text: str, fn, *args) -> None:
        try:
            fn(*args)
            done.append(text)
        except Exception:  # noqa: BLE001 — uma ação com erro não impede as outras
            log.exception("Ação da regra de alarme falhou: %s", text)

    # PTZ primeiro: a câmera já vai se mexendo enquanto o resto acontece
    for cid, token, name in ptz:
        attempt(f"{_channel_name(cid)} indo para {name}", hooks.ptz_goto, cid, token)
    for cid, seconds in record.items():
        attempt(f"Gravando {_channel_name(cid)} por {seconds} s", hooks.record, cid,
                ev.created_at, seconds)
    if open_live and ev.channel_id is not None:
        attempt(f"{_channel_name(ev.channel_id)} aberta no ao vivo", hooks.open_live,
                ev.channel_id)
    if popup:
        attempt("Alerta mostrado na tela", hooks.popup, ev)
    return done


def goto_preset_async(channel_id: int, token: str) -> None:
    """Move a câmera PTZ para a posição salva sem travar a interface; erros só vão para o log."""
    from ..devices import ptz
    ch = session().get(Channel, channel_id)  # banco: só na thread da interface
    target = ptz.target_for_channel(ch) if ch is not None else None
    if target is None or not token:
        log.warning("Regra de alarme: canal %s sem PTZ ONVIF, posição %s ignorada",
                    channel_id, token)
        return

    def job():
        try:
            ptz.client(target).goto(token)
        except Exception:  # noqa: BLE001
            ptz.forget(target)
            log.exception("Regra de alarme: falha ao mover o canal %s para a posição %s",
                          channel_id, token)

    EXECUTOR.submit(job)


def load_presets_async(channel_id: int, on_done, on_error) -> bool:
    """Busca as posições salvas da câmera em segundo plano.

    on_done(list[(token, nome)]) e on_error(str) são chamados na thread de trabalho: use
    sinais Qt para voltar à interface. Devolve False se o canal não tiver PTZ ONVIF.
    """
    from ..devices import ptz
    ch = session().get(Channel, channel_id)
    target = ptz.target_for_channel(ch) if ch is not None else None
    if target is None:
        return False

    def job():
        try:
            items = ptz.client(target).presets()
        except Exception as e:  # noqa: BLE001
            ptz.forget(target)
            on_error(str(e) or e.__class__.__name__)
            return
        on_done(items)

    EXECUTOR.submit(job)
    return True
