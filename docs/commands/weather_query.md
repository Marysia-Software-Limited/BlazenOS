# Komenda: `weather_query`

> Mówi pogodę: teraz albo na „jutro” / „pojutrze” / dzień tygodnia („w sobotę”: najbliższa sobota; szansa opadów, niebo, najniższa i najwyższa temperatura), dla podanej miejscowości lub domyślnej. Gdy prognozy na ten dzień nie ma, mówi to.

## Wyzwalacze (PL — runtime)

- „bprognozw.?bP<when>pojutrzebs+?:ws+P<place>[a-ząćęłńóśźż'’- ]+?s”
- „bprognozw.?bP<when>pojutrzeb”
- „?:pogodwniegw|baur[aęy]b|bile ?:jest dzie stopni|b?:jak ?:jest dzie ??:na dworzetrz|bczy b?:ędzie ?:zimnoo|gor?:ąco|mr?:óz|mro?:źno.b?:ws+P<place>[a-ząćęłńóśźż'’- ]+??:s+?:nadzie?s+P<when>pojutrzeb”
- „bP<when>pojutrzebs+?:b?:ędzies+??:ws+P<place>[a-ząćęłńóśźż'’- ]+?s+?:b?:ędzies+??:pogodwniegw|aurab”

## Triggers (EN — asset, wyłączony w runtime)

- "?:weather ?:is it|how many degrees|what?:'s it ?:be like outside|b?:is it ?:going to ??:be ??:coldb.bins+P<place>[a-z'’- ]+??:s+?:for?s+P<when>?:the day after tomorrow|tomorrowb"
- "?:weather ?:is it|how many degrees|what?:'s it ?:be like outside|b?:is it ?:going to ??:be ??:coldb.?bP<when>?:the day after tomorrow|tomorrowb?:.bins+P<place>[a-z'’- ]+?s[.?!]s?"
- "bP<when>?:the day after tomorrow|tomorrowb.??:weather ?:is it|how many degrees|what?:'s it ?:be like outside|b?:is it ?:going to ??:be ??:coldb?:.bins+P<place>[a-z'’- ]+?s[.?!]s?"
- "?:weather ?:is it|how many degrees|what?:'s it ?:be like outside|b?:is it ?:going to ??:be ??:coldb.?bins+P<place>[a-z'’-]+?: [a-z'’-]+{0,2}?s+?:bes+??:?:ons+??:?:thiss+?P<when>mondayb"

## Parametry

- —

*Źródło: `configs/intents/system.yaml` (action `tool_call`).*
