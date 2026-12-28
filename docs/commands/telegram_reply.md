# Komenda: `telegram_reply`

> Odpowiada na ostatnią wiadomość z Telegrama: treść (parametr `text`) jest czytana głosowo i wysyłana dopiero po potwierdzeniu „tak”. Formy jednoznaczne („odpisz …”, „odpowiedz na telegramie …”, „reply on telegram …”, „text back …”) pasują zawsze; gołe „odpowiedz …” nie pasuje, gdy stoi po nim „mi / na / po / proszę / czy”.

## Wyzwalacze (PL — runtime)

- „bodpowiedz na telegramie[s,:]+P<text>.+”
- „bodpisz?: na telegramie?[s,:]+P<text>.+”
- „bodpowiedz[s,:]+P<text>?:[ws]|j?:|i?:|n?:|p?:|c?:.”

## Triggers (EN — asset, wyłączony w runtime)

- "breply on telegram[s,:]+P<text>.+"
- "btext back[s,:]+P<text>.+"
- "breply[s,:]+P<text>?:[ws]|i?:|m?:|p?:|pleasew."

## Parametry

- text — treść odpowiedzi do wysłania

*Źródło: `configs/intents/system.yaml` (action `tool_call`).*
