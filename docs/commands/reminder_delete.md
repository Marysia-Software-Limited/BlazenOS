# Komenda: `reminder_delete`

> Kasuje alarm lub przypomnienie: po godzinie („o 7”, „jutro o ósmej”, „31 grudnia o 9”), po dniu bez godziny („na jutro”, „na piątek”, „na 31 grudnia”; gdy nic wtedy nie ma, mówi to), po temacie („o herbacie”, odmiana bez znaczenia), wszystkie („usuń wszystkie moje przypomnienia”, razem z budzikami; „usuń wszystkie budziki” — tylko budziki), a bez tematu i godziny najbliższe (przy słowie „budzik” najbliższy budzik, jeśli jakiś jest). Gdy pasuje kilka, czyta je i nie kasuje żadnego; gdy temat do niczego nie pasuje, mówi to i też nic nie kasuje.

## Wyzwalacze (PL — runtime)

- „bskasuj|odwołaj|anuluj|wyłączbs+tenj|moje|P<all>wszystkies+P<kind>alarmwP<text>.”

## Triggers (EN — asset, wyłączony w runtime)

- "bcancelbs+thes+of?s+P<kind>alarms?P<text>."

## Parametry

- —

*Źródło: `configs/intents/system.yaml` (action `tool_call`).*
