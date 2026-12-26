# Komenda: `list_reminders`

> Czyta przypomnienia i budziki od najbliższego: wszystkie albo z jednego dnia („na jutro”, „na piątek”) lub jego pory („na jutro rano”, „na dziś wieczorem”; godziny jak w `reminder_delete`). Gdy nic wtedy nie ma, mówi to. „W południe” bez dnia niczego nie zawęża.

## Wyzwalacze (PL — runtime)

- „jakie mam przypomnienia|co mam zaplanowane”
- „W?:?:hej|dżesiw|jessw|mi|jakie|które|są|lista|wszystkie|pokaż|podaj|powiedz|przeczytaj|odczytaj|czytaj|wymień|sprawdźW+moje przypomnienia”

## Triggers (EN — asset, wyłączony w runtime)

- "list reminders|what reminders|what do i have planned"
- "W?:?:heyW+my reminders"

## Parametry

- —

*Źródło: `configs/intents/system.yaml` (action `tool_call`).*
