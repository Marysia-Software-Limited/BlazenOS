# Komenda: `proxy_answer`

> Odpowiedź na otwarte pytanie od asystenta kodowania ("tak"/"nie"/"opcja druga"/"później") — po wake wordzie, tylko głosem właściciela i tylko gdy pytanie czeka (notify.yaml); bez pytania jest ignorowane. To samo z komputera: `jessica answer`.

## Wyzwalacze (PL — runtime)

- „opcja|numer|wybieram opcję? jeden|druga|trzecia|czwarta”
- „później|potem”

## Triggers (EN — asset, wyłączony w runtime)

- "option? one"
- "ask me later"

## Parametry

- —

*Źródło: `configs/intents/system.yaml` (action `noop`).*
