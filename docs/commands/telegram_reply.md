# Komenda: `telegram_reply`

> Odpowiada na ostatnią wiadomość z Telegrama: treść (parametr `text`) jest czytana głosowo i wysyłana dopiero po potwierdzeniu „tak”. Komenda nazywa kanał albo adresata: „odpisz …”, „odpisz/odpowiedz na telegramie …”, „odpisz/odpowiedz mu|jej|im …”, „reply on telegram …”, „text back …”, „text him|her|them back …”, „reply to him|her|them …”; wiodące „że” / „that” nie należy do treści. Gołe „odpowiedz …” i „reply …” nie są komendą — te same czasowniki otwierają też pytanie lub prośbę.

## Wyzwalacze (PL — runtime)

- „bod?:pisz[s,:]+?:mu[s,:]+?:żes+?P<text>.+”
- „bodpowiedz na telegramie[s,:]+?:żes+?P<text>.+”
- „bodpisz?: na telegramie?[s,:]+?:żes+?P<text>.+”

## Triggers (EN — asset, wyłączony w runtime)

- "btext ?:him back[s,:]+?:thats+?P<text>.+"
- "breply to ?:him[s,:]+?:thats+?P<text>.+"
- "breply on telegram[s,:]+P<text>.+"
- "btext back[s,:]+?:thats+?P<text>.+"

## Parametry

- text — treść odpowiedzi do wysłania

*Źródło: `configs/intents/system.yaml` (action `tool_call`).*
