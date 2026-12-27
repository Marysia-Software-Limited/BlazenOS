# Komenda: `rain_forecast`

> Akcja: `tool_call`.

## Wyzwalacze (PL — runtime)

- „bpadw.b?:ws+P<place>[a-ząćęłńóśźż'’- ]+?s+P<when>pojutrzes”
- „bP<when>pojutrzes+?:ws+P<place>[a-ząćęłńóśźż'’-]+?: [a-ząćęłńóśźż'’-]+{0,2}?s+?:b?:ędzies+padw”
- „b?:ws+P<place>[a-ząćęłńóśźż'’-]+?: [a-ząćęłńóśźż'’-]+{0,2}?s+?:b?:ędzies+?P<when>pojutrzes+?:b?:ędzies+padw”
- „b?:ws+P<place>[a-ząćęłńóśźż'’-]+?: [a-ząćęłńóśźż'’-]+{0,2}?s+?:?:dzi?:ś|dzisiaj|teraz|b?:ędzies+padw”

## Triggers (EN — asset, wyłączony w runtime)

- "rain.bins+P<place>[a-z'’- ]+?s+P<when>the day after tomorrows"
- "rain.?bP<when>the day after tomorrows+ins+P<place>[a-z'’- ]+?s"
- "rain.bins+P<place>[a-z'’- ]+?s"
- "P<when>the day after tomorrow.brainb"

## Parametry

- —

*Źródło: `configs/intents/system.yaml` (action `tool_call`).*
