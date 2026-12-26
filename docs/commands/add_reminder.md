# Komenda: `add_reminder`

> Ustawia przypomnienie, budzik lub wydarzenie. Czas cyframi albo słowami: „o siódmej trzydzieści”, „za kwadrans ósma”, „jutro wieczorem o 8”, „o 11 w nocy”, „za 3 dni o 8”, „za tydzień o 8”, „w piątek o 9”, „za tydzień w piątek o 9” i „w przyszłym tygodniu w piątek o 9” (piątek następnego tygodnia), „pierwszego o 9” (najbliższy taki dzień miesiąca), „31 grudnia o 9”, „pierwszego stycznia o ósmej”, „3.02 o 8” (najbliższa taka data, chyba że padnie rok), „za dziesięć minut”. Potwierdza godziną, a gdy to nie dziś, także dniem: „jutro”, „pojutrze”, „w piątek”, „31 grudnia”. Bez „rano”/„wieczorem” godzina jest na zegarze 24-godzinnym (najbliższa). Sama pora dnia ma swoją godzinę: „rano” i „przed południem” 8:00, „w południe” 12:00, „po południu” 15:00, „wieczorem” 19:00, „w nocy” 22:00 („jutro rano o lekach”; bez dnia najbliższa taka). Bez godziny i pory, także przy samej dacie, gdy pora „dziś” już minęła, i przy „w przyszłym tygodniu” bez dnia pyta „Na kiedy?”. „Przypomnij mi o ósmej odwołaj alarm” to też przypomnienie.

## Wyzwalacze (PL — runtime)

- „?:przypomnij?: mi?|?:ustaw P<kind>alarm[s,.:…]+P<text>.+”
- „P<text>obudźs+mnies+.+”

## Triggers (EN — asset, wyłączony w runtime)

- "?:remind me ?:an? ?P<kind>alarm[s,.:…]+P<text>.+"
- "P<text>wakes+me?:s+up?s+.+"

## Parametry

- —

*Źródło: `configs/intents/system.yaml` (action `tool_call`).*
