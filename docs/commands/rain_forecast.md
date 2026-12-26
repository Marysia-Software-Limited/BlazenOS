# Komenda: `rain_forecast`

> Akcja: `tool_call`.

## Wyzwalacze (PL — runtime)

- „bpadw.bP<when>pojutrzes+?:ws+P<place>[a-ząćęłńóśźż'’- ]+?s”
- „bP<when>pojutrzeb.bpadw.b?:ws+P<place>[a-ząćęłńóśźż'’- ]+?s”
- „?:czy ??:będzie ?bpadw.b?:ws+P<place>[a-ząćęłńóśźż'’- ]+?s”
- „?:czy ?P<when>pojutrze.bpadw”

## Triggers (EN — asset, wyłączony w runtime)

- "rain.bins+P<place>[a-z'’- ]+?s"
- "P<when>the day after tomorrow.brainb"
- "brainb.?P<when>the day after tomorrow"
- "when.brainb"

## Parametry

- —

*Źródło: `configs/intents/system.yaml` (action `tool_call`).*
