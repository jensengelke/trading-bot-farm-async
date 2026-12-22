# DAX Income strategy

Diese Strategie soll halb-automatisch umgesetzt werden. D.h. es werden keine Trades eröffnet, sondern nur "Ordervorschläge" gespeichert (ohne submit).

# Überblick
Die Strategie investiert bis zu 4 Tranchen gleichzeitig im Markt. An einem Tag, zu dem die Einstiegskriterien erfüllt sind, kann maximal eine Tranche aufgebaut werden. Sobald eine Tranche im Markt ist, wird ein Hedge aufgebaut. Sollten an einem Abend keine Tranchen mehr im Markt sein, wird auch der Hedge aufgelöst. Bei definierten Notfall-Ausstiegskriterien werden alle Tranchen glattgestellt.

# Position
Gehandelt wird ein Put Credit Spread auf den Dax.

## Underlying
Dax index options (trading class ODAX) Mit Verfall am Freitag um 13:00.

## Sizing
Pro 25000 EUR Net Asset Value des Depots wird ein Kontrakt verwendet

## Kontrakt-Kandidaten
### Strike
Short Put bei ca. Delta 0.1 (0.095 bis 0.11). 
Der long put liegt exakt 250 Punkte unter dem short put.
Ziel ist es mindestens 11,50 EUR pro Spread zu erlösen, d.h. der Midpoint zwischen Bid und Ask sollte mindestens 11,60 EUR betragen.

## Laufzeit
10 Tage bis Freitag in 4 Wochen. Damit sind Verfälle jeweils Freitags erlaubt. Wenn die aktuelle Woche als Woche 0 bezeichnet wird, dann in Woche 1,2,3, oder 4.

## Tradeauswahl
* Bevorzuge Strikes die durch 50 teilbar sind über Strikes die durch 25, aber nicht durch 50 teilbar sind.
* Bevorzuge Strikes die durch 250 teilbar sind.

Die genaue Auswahl der Laufzeit soll offene Positionen berücksichtigen. Die Positionen sollen möglichst über die möglichen Verfälle verteilt sein. Sollten mehrere Einstiege möglich sein, gilt diese Reihenfolge:
* Bevorzuge kurze Laufzeiten
* Bevorzuge gute Liquidität (kleine bid/ask Spanne), großes open interest.

Erstelle ein Bewertungssystem, in dem die möglichen Spreads verglichen werden.
Sortiere Laufzeiten von kurz nach lang und numeriere sie durch. Die laufende Nummer ist die Punktzahl in der Laufzeit dimension.
In der Strike Dimension gibt es 3 Punkte für die Strikes die 250 teilbar sind und 1 Punkt für Strikes die durch 50 teilbar sind. Die Spreadkombination mit der besten Punktzahl soll gewinnen.
Die Auswahl soll stündlich zwischen 10 Uhr und 17 Uhr Europe/Berlin Zeit erfolgen, an Tagen an denen die Einstiegskriterien erfüllt sind. Für die erste Auswahl des Tages soll eine Telegramnachricht mit der gesamten Bewertungstabelle verschickt werden.

# Einstiegsbedingungen
- VDAX unter 30
- Dax Index RSI zwischen 30 und 70
- Dax EMA 50 > Dax EMA 200 (auf Tagesbasis, Schlusskurse)
- Vortagesschluss von VIX9D unterhalb des Vortagesschluss von VIX
- Nach 10 Uhr Europe/Berlin
- Es sind maximal 3 andere Tranchen offen.

# Normaler Ausstieg
- Take profit order GTC bei 1 EUR

# Notfall Ausstieg (VIX Alarm)
Wenn an einem Abend der VIX9D über dem VIX schließt, werden am nächsten Morgen um 9 Uhr alle Tranchen glattgestellt.

# Hedge
Sobald eine Tranche im Markt ist (unabhängig davon wieviele weitere Tranchen aktiv sind), wird ein Hedge aufgebaut:
Butterfly auf den Dax:
* 1x long put ATM (nächst tiefere durch 50 teilbarer Strike)
* 2x short put 5% unter dem aktuellen Kurs (nächster durch 50 teilbarer Strike)
* 1x long put 8% unter dem aktuellen Kurs (nächster durch 50 teilbarer Strike)
Alle optionen werden mit dem Freitagsverfall, der am nächsten an 30 DTE liegt ausgesucht.

## Auflösen
Sollte ein VIX Alarm vorliegen UND alle bestehenden Tranchen aufgelöst worden sein, wird der Hedge bis 17:30 Europe/Berlin glattgestellt. (10 min vorher anfangen, um sicherzustellen, dass man auch einen Fill bekommt)

## Rollen
Der Hedge bleibt bestehen, so lange mindestens eine Tranche offen ist. Bei 7 DTE wird gerollt. Die neue Position hat die unter "Hedge" aufgeführten Eigenschaften. Dabei kann ein Debit anfallen.

# Klarstellungen (2026-12-21)

Ergebnis der Rückfragen. Diese Punkte haben Vorrang vor dem Text oben.

* **Hedge auflösen:** Der Hedge wird aufgelöst, sobald keine Tranche mehr im Markt ist und am Abend keine neue Tranche eröffnet wurde. Das gilt auch ohne VIX Alarm (z. B. wenn alle Tranchen ihren Take Profit erreicht haben).
* **Laufzeit-Punkte:** Kürzere Laufzeit ist besser. Laufzeiten von lang nach kurz sortieren und nummerieren, die kürzeste bekommt die höchste Punktzahl.
* **Strike-Punkte:** Innerhalb einer Dimension wird nicht addiert. Durch 250 teilbar = 3 Punkte (insgesamt, nicht 3+1), nur durch 50 teilbar = 1 Punkt, sonst 0 Punkte. Die Spreadkombination mit der höchsten Gesamtpunktzahl (Laufzeit + Strike) gewinnt.
* **VIX Alarm:** VIX9D > VIX am Vortagesschluss = Alarm. Alles andere (auch Gleichstand) ist kein Alarm.
* **Mindestlaufzeit:** 7 Tage. "Nächster Freitag" ist erlaubt, wenn er mindestens 7 Tage entfernt ist.
* **Vorschläge:** Der erste Vorschlag des Tages geht per Telegram raus und als Order mit `transmit=False`. Die Order wird bei jeder stündlichen Neubewertung angepasst. Ausgeführt gilt der Vorschlag, wenn die Order transmittiert wird (ggf. mit Änderungen); maßgeblich ist der `orderRef`. Sind die Einstiegsbedingungen nach mehreren Stunden oder zum Tagesende nicht mehr erfüllt, wird die Order storniert.
* **Take Profit:** Wird sofort als Bracket-Order Teil des Vorschlags. 1,00 Indexpunkte pro Option (Multiplikator 5, also 5 EUR pro Kontrakt).
* **Ausstiegs-Orders** (VIX Alarm, Hedge auflösen, Roll) werden als `transmit=False` Orders angelegt und bleiben im Orderbuch, bis sie ausgeführt werden.
* **RSI:** Periode 14, Schlusskurse, Glättung wie der TradingView Standard (`ta.rsi`, Wilder RMA). EMA wie TradingView (`ta.ema`). Nur abgeschlossene Tage.
* **Datenquellen (main, geprüft 2026-12-21):** VIX = `Index VIX CBOE USD`, VIX9D = `Index VIX9D CBOE USD`, VDAX = `Index V1X EUREX EUR`, DAX = `Index DAX EUREX EUR`. Alle vier lassen sich qualifizieren und liefern Tages-Historie (TRADES, 3 Jahre, ca. 750 Balken). Live-Kurse (Marktdatentyp 1) liefern auf `main` aktuell keinen Wert (Fehler 354, "required market data packages are not subscribed"); verzögerte Daten (Typ 3) funktionieren für alle vier.
* **Feiertage:** Der letzte verfügbare Schlusskurs genügt.
* **Sizing:** `NetLiquidation` des Kontos, auf dem der Bot läuft, in Basiswährung. 1 Kontrakt pro 25000 EUR.
* **Hedge-Größe:** 1 Butterfly für alle Tranchen bis zu 6 Kontrakte je Tranche, danach hochskalieren.
* **Strikes beim Hedge:** "nächster durch 50 teilbarer Strike" = nächster tieferer durch 50 teilbarer Strike.
* **Kein passender Strike:** Wenn kein Strike im Delta-Band den Mindestkredit erreicht, wird kein Trade vorgeschlagen.
* **Hedge aufbauen und rollen:** Der Hedge wird direkt nach Anlage der ersten Tranche aufgebaut und über einen eigenen `orderRef` erkannt. Gerollt wird bei 7 DTE zwischen 10 und 12 Uhr Europe/Berlin. Ist der Tag kein Handelstag, wird am nächsten Handelstag gerollt.
* **Handelsschluss:** Maßgeblich ist der Eurex Handelsschluss für DAX Optionen.

## Präzisierungen und Messungen (2026-12-21, Teil 2)

* **Punkte:** Strike durch 250 teilbar = 3, nur durch 50 teilbar = 1, sonst 0. Laufzeitpunkte werden nur über Laufzeiten vergeben, die mindestens einen Kandidaten im Delta-Band haben (kürzeste Laufzeit = höchste Punktzahl). Gesamtpunktzahl = Laufzeitpunkte + Strikepunkte, minus 1 Punkt für jede bestehende Tranche mit demselben Verfall (Verteilung der Positionen über die Verfälle).
* **Order-Form:** Bracket aus Kombi-Order (Parent) und GTC Take Profit (Child). Beide mit `transmit=False`, ein Transmit in TWS gibt beide frei.
* **Transmit:** Der Nutzer meldet sich mit einem anderen Benutzer in TWS / Client Portal an.
* **Messung `main`, Port 4002:** DAX Index: Fehler 354. ODAX Option (20270108 24500 P): Fehler 10089 ("required market data packages to access data via API are not subscribed", EUREX/OPT/Top). Verzögerte Daten (Typ 3) liefern ein Modell-Delta (-0,163), aber Bid, Ask und Last sind -1 (Messung nach Eurex Handelsschluss, nicht wiederholt während der Handelszeit).
* **Messung `main`, API Modus:** Beim Verbinden meldet das Gateway Fehler 321 "The API interface is currently in Read-Only mode". Orders (auch mit `transmit=False`) sind dort vermutlich nicht möglich. Nicht mit einer Order getestet.

## Messung nach Gateway Neustart (2026-12-22, 09:25 Berlin, Handelszeit)

* Vorher (09:14 bis 09:20) war das `main` Gateway nach dem Ruhezustand des Laptops halb tot (Ticks und Historie ohne Antwort, ohne Fehler). Ein Neustart (`deploy/force-gateway-restart.sh main`) behob das; die Messung davor ist wertlos.
* **Echtzeit (Typ 1):** DAX Index Fehler 354, ODAX Option Fehler 10089 ("required market data packages to access data via API are not subscribed", `EUREX/OPT/Top`). Keine Echtzeit-Kurse, auch nicht zur Handelszeit.
* **Verzögert (Typ 3):** DAX last 26030,84 (Schluss Vortag 25786,97), Bid/Ask -1. Optionen 20261230 P 24150 / 24200: Bid -1/1,5, Ask 5,0/3,7, Delta -0,008/-0,009. Verzögerte Optionsquotes sind also brauchbar sichtbar, aber nicht live, und für die 11,60-Kreditprüfung nicht geeignet.
* **API Modus:** Fehler 321 "Read-Only mode" besteht weiter.
* Damit gilt: Auf `main` ist das Paket "Eurex via API" nicht aktiv. Der Nutzer erwartete es dort. Zu klären: Abonnement im Konto prüfen (Client Portal, Market Data Subscriptions, "API" Häkchen / Nicht-Professional), danach Test auf `bot` (Port 4001).

## Messung nach neuem Marktdaten-Abonnement (2026-12-22, 09:38 Berlin, `main`, ohne Gateway Neustart)

Echtzeit (Typ 1), nur lesend, keine Orders:

| Instrument | Ergebnis |
|---|---|
| ODAX Optionen (20261230 P 24100 / 24150) | **live**: Bid/Ask 2,1/3,4 und 2,2/3,4, Delta -0,0095 / -0,0101, `marketDataType` 1 |
| FDAX Future (20270319) | **live**: 26246 / 26248 |
| DAX Index (`Index DAX EUREX EUR`) | weiter Fehler 354, kein Echtzeit-Kurs (verzögert verfügbar) |
| V1X (VDAX), VIX, VIX9D | weiter Fehler 354 (verzögert und Tages-Historie verfügbar) |
| API Modus | Fehler 321 "Read-Only mode" besteht weiter |

* Für die Spread-Auswahl (Bid/Ask, Delta) reicht die Option-Echtzeit. `undPrice` in den Greeks war leer, der Index-Kurs kommt also nicht aus den Greeks.
* Offen: Der aktuelle DAX Stand (für Hedge Strikes in % und RSI/EMA-Vergleich mit dem laufenden Kurs) ist nur verzögert oder über den FDAX Future live verfügbar. Entwurf: Entscheidungen nur auf abgeschlossenen Tagesbalken (steht so in der Spezifikation), Hedge Strikes aus dem verzögerten Index oder dem FDAX.
* VDAX "unter 30" nutzt den letzten verfügbaren Wert (verzögert oder letzter Schluss), VIX und VIX9D gehen mit dem Vortagesschluss aus der Tages-Historie.
* Orders mit `transmit=False` auf diesem Gateway sind weiter ungetestet, wegen Fehler 321.

## Test: `transmit=False` über Benutzergrenzen (2026-12-22, 09:55 bis 10:03, `main`)

* `READ_ONLY_API=no` gesetzt (installierte Quadlet Datei, `daemon-reload`, Neustart mit `deploy/force-gateway-restart.sh main`). Fehler 321 ist weg.
* Gestellt wurde ein Bracket (Parent: BUY 1 Kombi ODAX 20261230 Put 24150/23900, Limit -30,00, DAY; Child: SELL 1 Kombi, Limit -1,00, GTC), beide `transmit=False`, `orderRef` `probe_dax_income:test:entry` und `:takeprofit`. Das Gateway nahm beide an (`PendingSubmit`). Ein zweiter API Client (Client Id 94, `reqAllOpenOrders`) sah beide, aber **mit leerem `orderRef`**.
* **Die TWS Sitzung des Nutzers (anderer Benutzer, gleiches Konto) zeigte die Orders nicht.** Das entspricht der IB Dokumentation: nicht übertragene Orders existieren nur in der Sitzung (TWS oder Gateway), die sie erzeugt hat; sie gehen nicht an IB Server und gehen bei Neustart verloren.
* Beim Abbruch meldete das Gateway "Order Canceled - reason: Order was discarded"; es blieb nichts zurück, nichts wurde übertragen.
* **Folge:** Der Plan "Vorschlag = `transmit=False` Order, die der Nutzer in seiner TWS übermittelt" funktioniert nicht. Ein Vorschlag muss anders sichtbar gemacht werden (siehe Optionen in `docs/todo.md`).
* Referenz aus der TWS des Nutzers (Screenshot, vom Nutzer selbst gestellte Take Profits): `DAX Dec30 24500/24250 Bull Put` und `DAX Jan15 '27 24250/24000 Bull Put`, jeweils SELL, GTC, LMT -1,0, Ziel `SMART(EUREX)`, Mengen 4 und 3. Das ist genau die Form, die der Bot für den Take Profit verwenden soll (SELL Kombi, negatives Limit).

## Entscheidung: nur Telegram (2026-12-22)

Der Bot stellt keine Orders (auch keine mit `transmit=False`). Jeder Vorschlag ist eine Telegram Nachricht, der Nutzer gibt die Order selbst in TWS ein. Das ersetzt diese früheren Festlegungen:

* **Vorschlag:** Telegram Nachricht mit Legs, Menge, Limit und Take Profit (SELL Kombi, Limit -1,00, GTC). Keine Order im Gateway, kein `orderRef`.
* **"Ausgeführt":** Der Bot erkennt eine Tranche am Portfolio (`ib.portfolio()`, Paarung wie in `dax_spread_observation`), nicht an einem `orderRef`. Der Hedge wird ebenso an seiner Form erkannt (Put Butterfly 1/-2/1, gleiche Laufzeit).
* **Take Profit:** Er steht im Vorschlag. Nach der Ausführung prüft der Bot über die offenen Orders (wie `audit_take_profit_orders`), ob der GTC Take Profit existiert, und meldet es sonst.
* **Ausstiege** (VIX Alarm, Hedge auflösen, Roll): Telegram Nachrichten mit den Orders zum Eingeben. Sie werden wiederholt, bis das Portfolio zeigt, dass die Position weg ist.
* **Stornieren:** Entfällt, es gibt keine Order des Bots. Sind die Einstiegsbedingungen nicht mehr erfüllt, schickt der Bot eine Nachricht "Vorschlag nicht mehr gültig".
* **Konto:** `main` genügt (der Bot braucht nur Marktdaten und Portfolio, `READ_ONLY_API=yes` reicht wieder). Die Option Echtzeit Daten dort sind vorhanden.

## Entscheidung: Bestätigung per Telegram, Bot platziert die Orders (2026-12-22, Nachmittag)

Ersetzt die Entscheidung "nur Telegram" und die stündlichen Vorschläge. Der Bot stellt Orders, aber nur nach Bestätigung per Telegram Button.

* **Tägliche Nachricht:** An einem Tag, an dem Positionen eröffnet werden dürfen, genau eine Telegram Nachricht um 10:00 Europe/Berlin: Kandidaten in Reihenfolge der Präferenz (Rang nach Punkten) und eine Liste der bestehenden Positionen (Tranchen, Hedge). Keine stündlichen Nachrichten.
* **Buttons:** "Annehmen 1", "Annehmen 2", ... je Kandidat, "Aktualisieren" und "Ablehnen". Ablehnen = Ruhe für den Rest des Tages.
* **Aktualisieren:** Berechnet die Kandidaten mit aktuellen Preisen neu, gleiche Auswahl an Varianten. Der Nutzer antwortet danach zeitnah, spätestens nach 5 Minuten, damit die Optionspreise noch passen.
* **Gültigkeit:** 300 s nach der letzten Aktualisierung (bzw. nach dem Senden). Danach ist "Annehmen" abgelaufen.
* **Annehmen:** Die Order geht zum Mid Preis, ohne Nachziehen (`LimitOrder`, kein `LimitChaser`), übertragen, mit `orderRef`. Nach dem Fill wird der GTC Take Profit angelegt.
* **Wer antwortet:** Nur der konfigurierte Nutzer. Im privaten Chat ist die Nutzer ID gleich der `chat_id`; geprüft werden `from.id` und `chat.id`, alles andere wird ignoriert und protokolliert. Jeder Vorschlag ist einmal verwendbar.
* **Varianten:** Alle Kandidaten, die die Filter bestehen, nach Rang sortiert (Obergrenze siehe `docs/todo.md`).
* **Hedge:** Eigene Bestätigung nach dem gleichen Muster (Varianten, Aktualisieren, Ablehnen, Order zum Mid). Sobald eine Tranche offen ist, prüft der Bot, ob ein passender Hedge im Portfolio existiert. Wenn nicht, schlägt er einen vor.
* **VIX Alarm:** Keine automatische Aktion. Der Bot wartet auf die Bestätigung per Telegram. Die genauen Ordertypen zum Schließen (Tranchen, Hedge, Roll) sind noch offen und stehen als TODO in `docs/todo.md`.
* **Zweiter Bot Token:** Für die Bestätigungen wird ein eigener Telegram Bot angelegt (nur ein `getUpdates` Leser pro Token). Anleitung: `docs/telegram.md`, Abschnitt "Step 1b".
* **Instanz:** Läuft auf `main` (Echtzeit ODAX vorhanden, `READ_ONLY_API=no` bleibt). Die Instanzen wurden am 2026-12-22 umbenannt: `live-read` heißt jetzt `main`, `live` heißt `bot`. Ältere Abschnitte oben und die Historie nennen teils noch die alten Namen.
