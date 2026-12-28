# Komenda: `telegram_send`

> Wysyła nową wiadomość na Telegramie do nazwanej osoby z listy kontaktów: treść czyta na głos i wysyła dopiero po „potwierdzam”.

## Wyzwalacze (PL — runtime)

- „b?:napiszlijs+dos+P<who>w+?:s+w+?s+nas+telegramie[s,:]+?:żes+?P<text>.+”
- „b?:napiszlijs+nas+telegramies+dos+P<who>w+[s,:]+?:żes+?P<text>.+”

## Triggers (EN — asset, wyłączony w runtime)

- "b?:messages+P<who>w+?:s+w+?s+ons+telegram[s,:]+?:thats+?P<text>.+"

## Parametry

- who — do kogo; text — treść wiadomości

*Źródło: `configs/intents/system.yaml` (action `tool_call`).*
