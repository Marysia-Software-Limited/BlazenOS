# Komenda: `weather_query`

> Akcja: `tool_call`.

## Wyzwalacze (PL — runtime)

- „pogodw.b?:ws+P<place>[a-ząćęłńóśźż'’- ]+?s”
- „pogodw|jaka jest aura|śniegw|temperaturw”
- „baur[aęy]b”
- „ile jest dzie dziś |dzisiaj |teraz |jutro stopni”

## Triggers (EN — asset, wyłączony w runtime)

- "?:weather.bins+P<place>[a-z'’- ]+?s"
- "weather|forecast|temperaturw|bsnowb|is it going to snow"
- "how cold is it|how many degrees|what's it like outside|is it cold outside?s"

## Parametry

- —

*Źródło: `configs/intents/system.yaml` (action `tool_call`).*
