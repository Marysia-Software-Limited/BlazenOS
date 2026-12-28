# Komendy głosowe Jessiki — INDEX

**Lista komend jest ZAMKNIĘTA** (decyzja 2026-09-08): Jessica wykonuje
wyłącznie to, co tu opisano. Niedopasowana wypowiedź → sygnał „nie
zrozumiałam”; rozmowę z LLM otwiera wyłącznie komenda `ai_query`
(„sprawdź …”). Plik generowany przez `scripts/gen-command-docs.py` —
opisy edytuj w mapach DESC/ENGINE_COMMANDS tego skryptu.

Komend: **108**.

| Komenda | Opis |
|---|---|
| [`add_reminder`](add_reminder.md) | Ustawia przypomnienie, budzik lub wydarzenie. |
| [`ai_query`](ai_query.md) | Jedyne wejście do rozmowy z LLM (zamknięta lista komend). |
| [`apply_change`](apply_change.md) | Akcja: `confirm_loud`. |
| [`audiobook_play`](audiobook_play.md) | Akcja: `tool_call`. |
| [`call_accept`](call_accept.md) | Odbiera przychodzące połączenie ("odbierz"/"halo") — działa BEZ wake worda, dopóki dzwonek trwa; bez dzwonka jest ignorowane. |
| [`call_peer`](call_peer.md) | Dzwoni do drugiego węzła Jessiki ("zadzwoń do błazna/bereta") — dzwonek + odbieranie głosem po drugiej stronie, potem pełny duplex audio przez tailnet (intercom. |
| [`call_reject`](call_reject.md) | Odrzuca przychodzące połączenie ("odrzuć"/"nie teraz") — jak call_accept, tylko w oknie dzwonka. |
| [`cancel_change`](cancel_change.md) | Akcja: `cancel_pending`. |
| [`chapter_next`](chapter_next.md) | Akcja: `media_transport`. |
| [`chapter_prev`](chapter_prev.md) | Akcja: `media_transport`. |
| [`claude_budget`](claude_budget.md) | Akcja: `tool_call`. |
| [`cloud_kill_switch`](cloud_kill_switch.md) | Akcja: `mutate`. |
| [`cloud_re_enable`](cloud_re_enable.md) | Akcja: `mutate`. |
| [`daily_briefing`](daily_briefing.md) | Akcja: `tool_call`. |
| [`date_query`](date_query.md) | Mówi dzisiejszą datę (lokalny zegar, bez LLM). |
| [`detect_language`](detect_language.md) | Akcja: `unpin_language`. |
| [`disable_ssh`](disable_ssh.md) | Wyłącza dostęp SSH. |
| [`email_list_unread`](email_list_unread.md) | Akcja: `tool_call`. |
| [`email_reply`](email_reply.md) | Akcja: `enter_dictation`. |
| [`enable_ssh`](enable_ssh.md) | Włącza dostęp SSH (ścieżka ratunkowa). |
| [`fabric_join_existing`](fabric_join_existing.md) | Akcja: `tool_call`. |
| [`fabric_kick_peer`](fabric_kick_peer.md) | Akcja: `tool_call`. |
| [`fabric_leave`](fabric_leave.md) | Akcja: `tool_call`. |
| [`fabric_pair_new_device`](fabric_pair_new_device.md) | Akcja: `tool_call`. |
| [`fabric_route_buds`](fabric_route_buds.md) | Akcja: `tool_call`. |
| [`fabric_route_speaker`](fabric_route_speaker.md) | Akcja: `tool_call`. |
| [`fabric_share_internet`](fabric_share_internet.md) | Akcja: `tool_call`. |
| [`fabric_show_on_tablet`](fabric_show_on_tablet.md) | Akcja: `tool_call`. |
| [`fabric_stop_share_internet`](fabric_stop_share_internet.md) | Akcja: `tool_call`. |
| [`fabric_use_local_brain`](fabric_use_local_brain.md) | Akcja: `mutate`. |
| [`fabric_use_pi_brain`](fabric_use_pi_brain.md) | Akcja: `mutate`. |
| [`facebook_add_friend`](facebook_add_friend.md) | Akcja: `tool_call`. |
| [`facebook_feed`](facebook_feed.md) | Akcja: `tool_call`. |
| [`facebook_messenger`](facebook_messenger.md) | Akcja: `tool_call`. |
| [`gemini_ask`](gemini_ask.md) | Akcja: `tool_call`. |
| [`gemini_deep_research`](gemini_deep_research.md) | Akcja: `tool_call`. |
| [`go_to_sleep`](go_to_sleep.md) | Usypia nasłuch komend (wake word nadal działa). |
| [`learning_summary`](learning_summary.md) | Akcja: `tool_call`. |
| [`library_search`](library_search.md) | Akcja: `tool_call`. |
| [`list_audiobooks`](list_audiobooks.md) | Akcja: `tool_call`. |
| [`list_commands`](list_commands.md) | Akcja: `tool_call`. |
| [`list_languages`](list_languages.md) | Akcja: `tool_call`. |
| [`list_notes`](list_notes.md) | Akcja: `tool_call`. |
| [`list_reminders`](list_reminders.md) | Czyta przypomnienia i budziki od najbliższego: wszystkie albo z jednego dnia („na jutro”, „na piątek”) lub jego pory („na jutro rano”, „na dziś wieczorem”; godziny jak w `reminder_delete`). |
| [`listen_pause`](listen_pause.md) | Akcja: `tool_call`. |
| [`listen_resume`](listen_resume.md) | Akcja: `tool_call`. |
| [`listen_status`](listen_status.md) | Akcja: `tool_call`. |
| [`media_pause`](media_pause.md) | Akcja: `media_transport`. |
| [`media_play`](media_play.md) | Akcja: `tool_call`. |
| [`media_resume`](media_resume.md) | Akcja: `media_transport`. |
| [`memory_count`](memory_count.md) | Akcja: `tool_call`. |
| [`memory_delete_last`](memory_delete_last.md) | Akcja: `tool_call`. |
| [`memory_search`](memory_search.md) | Akcja: `tool_call`. |
| [`music_next`](music_next.md) | Akcja: `tool_call`. |
| [`music_now_playing`](music_now_playing.md) | Akcja: `tool_call`. |
| [`music_play`](music_play.md) | Akcja: `tool_call`. |
| [`music_prev`](music_prev.md) | Akcja: `tool_call`. |
| [`music_shuffle`](music_shuffle.md) | Akcja: `tool_call`. |
| [`name_set_get`](name_set_get.md) | Ustawia/odczytuje imię właściciela (profil). |
| [`news_brief`](news_brief.md) | Akcja: `tool_call`. |
| [`news_briefing`](news_briefing.md) | Czyta skrót wiadomości ze skonfigurowanych źródeł. |
| [`note_create`](note_create.md) | Akcja: `tool_call`. |
| [`note_recall`](note_recall.md) | Akcja: `tool_call`. |
| [`privacy_what_do_you_know`](privacy_what_do_you_know.md) | Akcja: `tool_call`. |
| [`proxy_answer`](proxy_answer.md) | Odpowiedź na otwarte pytanie od asystenta kodowania ("tak"/"nie"/"opcja druga"/"później") — po wake wordzie, tylko głosem właściciela i tylko gdy pytanie czeka (notify. |
| [`radio_by_name`](radio_by_name.md) | Gra stację radiową. |
| [`radio_play`](radio_play.md) | Akcja: `tool_call`. |
| [`radio_stop`](radio_stop.md) | Akcja: `tool_call`. |
| [`rain_forecast`](rain_forecast.md) | Akcja: `tool_call`. |
| [`reboot`](reboot.md) | Restart urządzenia (z potwierdzeniem). |
| [`recall_notes`](recall_notes.md) | Wyszukiwanie w pamięci (notatki + memo głosowe). |
| [`recommend`](recommend.md) | Rekomendacja książki/muzyki z lokalnej biblioteki. |
| [`register_casual`](register_casual.md) | Akcja: `mutate`. |
| [`register_formal`](register_formal.md) | Akcja: `mutate`. |
| [`remember_note`](remember_note.md) | Akcja: `tool_call`. |
| [`remember_note`](remember_note.md) | Zapisuje notatkę (tekst + audio wypowiedzi, gdy klip jest świeży). |
| [`reminder_create`](reminder_create.md) | Akcja: `tool_call`. |
| [`reminder_delete`](reminder_delete.md) | Kasuje alarm lub przypomnienie: po godzinie („o 7”, „jutro o ósmej”, „31 grudnia o 9”), po dniu bez godziny („na jutro”, „na piątek”, „na 31 grudnia”) albo po jego porze („na jutro rano”, „w piątek wieczorem”; „rano” i „przed południem” to 5–12, „w południe” 11–14, „po południu” 12–18, „wieczorem” 18–23, „w nocy” 22–5 następnego dnia; sama pora to dziś, a gdy już minęła, jutro; „w południe” bez dnia to godzina 12:00) — gdy nic wtedy nie ma, mówi to; po temacie („o herbacie”, odmiana bez znaczenia), wszystkie („usuń wszystkie moje przypomnienia”, razem z budzikami; „usuń wszystkie budziki” — tylko budziki), a bez tematu i godziny najbliższe (przy słowie „budzik” najbliższy budzik, jeśli jakiś jest). |
| [`reminders`](reminders.md) | Ustawia i wylicza przypomnienia. |
| [`repeat_last`](repeat_last.md) | Powtarza ostatnią odpowiedź. |
| [`set_name`](set_name.md) | Akcja: `tool_call`. |
| [`shutdown`](shutdown.md) | Wyłączenie urządzenia (z potwierdzeniem). |
| [`site_read`](site_read.md) | Pobiera i streszcza stronę WWW. |
| [`sport_brief`](sport_brief.md) | Akcja: `tool_call`. |
| [`stop_talking`](stop_talking.md) | Natychmiast przerywa wypowiedź/przetwarzanie. |
| [`switch_language`](switch_language.md) | Przełącza język (runtime: polski). |
| [`switch_voice`](switch_voice.md) | Zmienia głos TTS. |
| [`telegram_read`](telegram_read.md) | Czyta jeszcze raz ostatnie wiadomości tekstowe z Telegrama, od najstarszej (najwyżej 20, z pamięci mostka). |
| [`telegram_read_last`](telegram_read_last.md) | Czyta jeszcze raz ostatnią wiadomość tekstową z Telegrama (z pamięci mostka; po restarcie nie ma czego czytać). |
| [`telegram_reply`](telegram_reply.md) | Odpowiada na ostatnią wiadomość z Telegrama: treść (parametr `text`) jest czytana głosowo i wysyłana dopiero po „potwierdzam”. |
| [`telegram_send`](telegram_send.md) | Wysyła nową wiadomość na Telegramie do nazwanej osoby z listy kontaktów: treść czyta na głos i wysyła dopiero po „potwierdzam”. |
| [`time_query`](time_query.md) | Mówi aktualny czas (lokalny zegar, bez LLM). |
| [`voice_learn`](voice_learn.md) | Uczy się głosu właściciela (5 próbek + imię). |
| [`voice_memo_play`](voice_memo_play.md) | Akcja: `tool_call`. |
| [`voice_memo_play_last`](voice_memo_play_last.md) | Akcja: `tool_call`. |
| [`voice_memo_record`](voice_memo_record.md) | Akcja: `tool_call`. |
| [`voice_note`](voice_note.md) | Dyktowanie i odsłuch notatek głosowych. |
| [`volume_down`](volume_down.md) | Ciszej o 30 pp (media; nigdy poniżej 10%). |
| [`volume_set`](volume_set.md) | Ustawia głośność na wskazany procent. |
| [`volume_up`](volume_up.md) | Głośniej o 30 pp (media; nigdy poniżej 10%). |
| [`wake_ack`](wake_ack.md) | Krótkie potwierdzenie obecności po wake wordzie. |
| [`wake_up`](wake_up.md) | Przywraca nasłuch. |
| [`weather`](weather.md) | Prognoza pogody. |
| [`weather_query`](weather_query.md) | Mówi pogodę: teraz albo na „jutro” / „pojutrze” / dzień tygodnia („w sobotę”: najbliższa sobota; szansa opadów, niebo, najniższa i najwyższa temperatura), dla podanej miejscowości lub domyślnej. |
| [`web_read_page`](web_read_page.md) | Akcja: `tool_call`. |
| [`what_can_you_do`](what_can_you_do.md) | Akcja: `say`. |
| [`what_date`](what_date.md) | Akcja: `tool_call`. |
| [`what_time`](what_time.md) | Akcja: `tool_call`. |
