# DAX Income strategy

Diese Strategie soll halb-automatisch umgesetzt werden. 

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