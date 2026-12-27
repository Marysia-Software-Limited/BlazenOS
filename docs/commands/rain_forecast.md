# Komenda: `rain_forecast`

> Akcja: `tool_call`.

## Wyzwalacze (PL — runtime)

- „bP<when>pojutrzeb.?:bpada?:ć?b|bdeszczw|bopadw|bparasolw.b?:poniedzia?:łek|wtorek|?:środ[aęe]|czwartek|pi?:ątek|sobot[aęe]|niedziel[aęe]b”
- „?:bpada?:ć?b|bdeszczw|bopadw|bparasolw.?bP<when>pojutrzeb.b?:poniedzia?:łek|wtorek|?:środ[aęe]|czwartek|pi?:ątek|sobot[aęe]|niedziel[aęe]b”
- „?:bpada?:ć?b|bdeszczw|bopadw|bparasolw.?b?:ws+P<place>[a-ząćęłńóśźż'’-]+?: [a-ząćęłńóśźż'’-]+{0,2}?s+?:?:dzi?:ś|dzisiaj|teraz|jaka|jest|tam|mamy|b?:ędzie|b?:ęd?:ąs+?:ws+?:?:t?:ę|najbli?:ższw+|przysz?:łw+s+?P<when>poniedzia?:łek|wtorek|?:środ[aęe]|czwartek|pi?:ątek|sobot[aęe]|niedziel[aęe]b”
- „b?:ws+P<place>[a-ząćęłńóśźż'’-]+?: [a-ząćęłńóśźż'’-]+{0,2}?s+?:?:dzi?:ś|dzisiaj|teraz|jaka|jest|tam|mamy|b?:ędzie|b?:ęd?:ąs+?:ws+?:?:t?:ę|najbli?:ższw+|przysz?:łw+s+?P<when>poniedzia?:łek|wtorek|?:środ[aęe]|czwartek|pi?:ątek|sobot[aęe]|niedziel[aęe]b.?:bpada?:ć?b|bdeszczw|bopadw|bparasolw”

## Triggers (EN — asset, wyłączony w runtime)

- "bP<when>the day after tomorrowb.?:brainb.b?:mondayb"
- "?:brainb.?bP<when>the day after tomorrowb.b?:mondayb"
- "?:brainb.?bins+P<place>[a-z'’-]+?: [a-z'’-]+{0,2}?s+?:?:ons+??:?:thiss+?P<when>mondayb"
- "bins+P<place>[a-z'’-]+?: [a-z'’-]+{0,2}?s+?:?:ons+??:?:thiss+?P<when>mondayb.?:brainb"

## Parametry

- —

*Źródło: `configs/intents/system.yaml` (action `tool_call`).*
