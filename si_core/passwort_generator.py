# -*- coding: utf-8 -*-
"""Kryptografischer Passwort-Generator für deutsche Passphrasen (si_core)."""
from __future__ import annotations

import secrets

DEUTSCHE_WOERTER: tuple[str, ...] = (
    "Apfel", "Ast", "Bach", "Bahn", "Bank", "Berg", "Birne", "Blatt", "Blick", "Blitz",
    "Blume", "Boden", "Bogen", "Boot", "Brief", "Bruecke", "Buch", "Burg", "Dach", "Damm",
    "Dampf", "Decke", "Deich", "Dorf", "Draht", "Druck", "Dunst", "Eiche", "Eimer", "Eisen",
    "Engel", "Erde", "Fackel", "Faden", "Falke", "Falle", "Farbe", "Farn", "Feder", "Feuer",
    "Fichte", "Fisch", "Flamme", "Fluss", "Fogel", "Form", "Forst", "Fracht", "Frost", "Fuchs",
    "Gabel", "Garten", "Gast", "Geist", "Geld", "Glocke", "Glut", "Gold", "Gras", "Grenze",
    "Grund", "Hafen", "Hagel", "Hahn", "Halle", "Hammer", "Hand", "Harfe", "Harz", "Haube",
    "Haus", "Heide", "Helm", "Herbst", "Herz", "Himmel", "Hirsch", "Hof", "Holz", "Honig",
    "Horn", "Huetten", "Insel", "Jacke", "Jaeger", "Jahr", "Jubel", "Kabel", "Kahn", "Kaiser",
    "Kalb", "Kalk", "Kamm", "Kanal", "Kante", "Kapelle", "Karte", "Kasten", "Kater", "Kehle",
    "Keil", "Kelch", "Keller", "Kerze", "Kessel", "Kette", "Kiefern", "Kind", "Kirche", "Kissen",
    "Kiste", "Klang", "Klappe", "Kleid", "Klinge", "Klippe", "Kloster", "Knopf", "Kohle", "Kompass",
    "Kopf", "Korb", "Korn", "Kraft", "Kran", "Kranz", "Kreide", "Kreis", "Kreuz", "Krieg",
    "Krone", "Krug", "Kueste", "Kugel", "Kuh", "Kunst", "Kupfer", "Laden", "Laenge", "Lager",
    "Lamm", "Lampe", "Land", "Lanze", "Laterne", "Laub", "Lauf", "Laut", "Leder", "Lehm",
    "Lehrer", "Leine", "Leiter", "Licht", "Lied", "Lilie", "Linde", "Linie", "Lippe", "List",
    "Loewe", "Lohn", "Lok", "Lot", "Luft", "Lunge", "Macht", "Maler", "Malz", "Mantel",
    "Markt", "Marmor", "Maske", "Mauer", "Maus", "Meer", "Mehl", "Meister", "Menge", "Messer",
    "Metall", "Meter", "Milch", "Mine", "Minze", "Mitte", "Moebel", "Moench", "Moor", "Moos",
    "Morgen", "Motor", "Muehle", "Muenze", "Mund", "Muschel", "Musik", "Muster", "Nabel", "Nacht",
    "Nadel", "Nagel", "Name", "Narbe", "Nase", "Nebel", "Neffe", "Nest", "Netz", "Nickel",
    "Norden", "Note", "Notiz", "Nuss", "Obst", "Ofen", "Ohr", "Oel", "Onkel", "Oper",
    "Orden", "Orgel", "Ort", "Osten", "Pakt", "Palast", "Palette", "Palme", "Paket", "Papier",
    "Park", "Pass", "Paste", "Pause", "Perle", "Pfeil", "Pferd", "Pfirsich", "Pflanze", "Pfosten",
    "Pfad", "Pilz", "Pinie", "Pinsel", "Plan", "Platte", "Platz", "Pol", "Post", "Pracht",
    "Preis", "Presse", "Prinz", "Probe", "Punkt", "Quelle", "Quer", "Rabe", "Rad", "Rahmen",
    "Rand", "Ranke", "Rasen", "Rast", "Rat", "Rathaus", "Ratte", "Raub", "Rauch", "Raum",
    "Rebe", "Recht", "Rede", "Regel", "Regen", "Reh", "Reich", "Reihe", "Reis", "Reise",
    "Rennen", "Rente", "Rest", "Richter", "Riegel", "Riemen", "Riese", "Rind", "Ring", "Rinne",
    "Riss", "Ritter", "Rock", "Rohr", "Rolle", "Roman", "Rose", "Rost", "Rot", "Route",
    "Ruder", "Ruecken", "Ruf", "Ruhe", "Ruhm", "Runde", "Saal", "Saat", "Sache", "Sack",
    "Saebel", "Saeule", "Saft", "Saite", "Salz", "Same", "Samt", "Sand", "Sarg", "Sattel",
    "Satz", "Sau", "Schaf", "Schale", "Schall", "Schar", "Schatten", "Schatz", "Schaum", "Scheibe",
    "Schein", "Schelle", "Schere", "Scheune", "Schicht", "Schild", "Schilf", "Schirm", "Schlacht", "Schlaf",
    "Schlag", "Schlamm", "Schlange", "Schloss", "Schlund", "Schluss", "Schmalz", "Schmerz", "Schmied", "Schnee",
    "Schnitt", "Scholle", "Schoen", "Schopf", "Schoss", "Schrank", "Schreck", "Schrei", "Schrift", "Schritt",
    "Schrott", "Schub", "Schuh", "Schuld", "Schule", "Schulter", "Schuppe", "Schuss", "Schutz", "Schwamm",
    "Schwan", "Schwarm", "Schwarz", "Schweiss", "Schwelle", "Schwert", "Schwester", "Segel", "Seide", "Seife",
    "Seil", "Seite", "Sekunde", "Senf", "Sense", "Sessel", "Silber", "Sinn", "Sirup", "Sitz",
    "Skizze", "Socke", "Sohle", "Soldat", "Sommer", "Sonne", "Sorge", "Spalte", "Span", "Spange",
    "Speer", "Speicher", "Speise", "Spiegel", "Spiel", "Spiess", "Spinne", "Spitze", "Spor", "Sport",
    "Spott", "Sprache", "Sprung", "Spur", "Staat", "Stab", "Stadt", "Stahl", "Stall", "Stamm",
    "Stand", "Stange", "Stark", "Start", "Staub", "Steg", "Stein", "Stelle", "Stempel", "Stern",
    "Steuer", "Stich", "Stiefel", "Stiel", "Stift", "Stil", "Stille", "Stimme", "Stirn", "Stock",
    "Stoff", "Stolz", "Stopp", "Storch", "Stoss", "Strahl", "Strand", "Strasse", "Strauss", "Strecke",
    "Streifen", "Streit", "Strom", "Stube", "Stueck", "Stufe", "Stuhl", "Stumpf", "Sturm", "Suche",
    "Sueden", "Summe", "Sumpf", "Suppe", "Tafel", "Tag", "Takt", "Tal", "Taler", "Tanne",
    "Tante", "Tanz", "Tasche", "Tasse", "Tat", "Taube", "Taucher", "Teich", "Teig", "Teil",
    "Teller", "Tempel", "Teppich", "Termin", "Text", "Thron", "Tief", "Tier", "Tinte", "Tisch",
    "Titel", "Tochter", "Toene", "Ton", "Tonne", "Topf", "Tor", "Torf", "Torte", "Traeger",
    "Traene", "Trag", "Trank", "Traube", "Traum", "Treffer", "Treppe", "Treue", "Trieb", "Trikot",
    "Tritt", "Trocken", "Trommel", "Tropfen", "Trost", "Tuch", "Tuecke", "Tuer", "Tuerke", "Turm",
    "Ufer", "Uhr", "Ulme", "Umfang", "Umhang", "Umriss", "Umweg", "Unfall", "Unkraut", "Unrecht",
    "Unruhe", "Unter", "Urteil", "Vater", "Veilchen", "Ventil", "Verband", "Verein", "Verlust", "Vers",
    "Vetter", "Vieh", "Vogel", "Volk", "Voll", "Vorrat", "Vorsatz", "Wache", "Wachs", "Waffe",
    "Wage", "Wagen", "Wahl", "Wahr", "Waise", "Wald", "Wall", "Walze", "Wand", "Wange",
    "Wanne", "Wappen", "Ware", "Warm", "Warnung", "Warte", "Wasser", "Watte", "Weber", "Wechsel",
    "Wecker", "Weg", "Weide", "Weihe", "Wein", "Weise", "Weiss", "Weite", "Weizen", "Welle",
    "Welt", "Wendung", "Werk", "Wert", "Wesen", "Westen", "Wette", "Wetter", "Wicht", "Wicke",
    "Wiese", "Wiesel", "Wild", "Wille", "Wind", "Winkel", "Winter", "Wipfel", "Wirbel", "Wirt",
    "Wissen", "Witz", "Woche", "Woerter", "Wolke", "Wolle", "Wort", "Wunde", "Wunsch", "Wuerde",
    "Wuerfel", "Wuerze", "Wueste", "Wut", "Zacke", "Zahl", "Zahn", "Zange", "Zapfen", "Zauber",
    "Zaun", "Zeche", "Zecke", "Zehe", "Zeichen", "Zeile", "Zeit", "Zelle", "Zelt", "Zement",
    "Zentrum", "Zeuge", "Ziegel", "Ziege", "Ziel", "Zier", "Ziffer", "Zimmer", "Zinn", "Zins",
    "Zipfel", "Zirkel", "Zitrone", "Zoll", "Zone", "Zoo", "Zopf", "Zorn", "Zucker", "Zug",
    "Zukunft", "Zunge", "Zweig", "Zweifel", "Zweig", "Zwiebel", "Zwilling", "Zwirn", "Zwoelf",
)


def _wort_mit_grossbuchstabe(wort: str) -> str:
    cleaned = (wort or "").strip()
    if not cleaned:
        return "Wort"
    return cleaned[0].upper() + cleaned[1:]


def generiere_deutsches_passwort(
    anzahl_woerter: int = 4,
    anzahl_zahlen: int = 2,
    trennzeichen: str = "-",
) -> str:
    """
    Erzeugt ein kryptografisch zufälliges Passwort im Muster
    ``Wort-Wort<Z>-Wort<Z>-Wort`` (Großschreibung am Wortanfang, mindestens 2 Zahlen).
    """
    wort_anzahl = max(4, int(anzahl_woerter))
    zahlen_anzahl = max(2, int(anzahl_zahlen))
    sep = trennzeichen if trennzeichen is not None else "-"

    woerter = [
        _wort_mit_grossbuchstabe(secrets.choice(DEUTSCHE_WOERTER))
        for _ in range(wort_anzahl)
    ]

    # Einzelne Ziffern (0-9) verteilen, sodass Wort-Wort4-Wort2-Wort entsteht
    ziffern = [str(secrets.randbelow(10)) for _ in range(zahlen_anzahl)]

    # Zielpositionen: bevorzugt Index 1 und 2 (bei >= 4 Wörtern)
    positionen: list[int] = []
    kandidaten = list(range(1, wort_anzahl))
    for pos in (1, 2):
        if pos in kandidaten and len(positionen) < zahlen_anzahl:
            positionen.append(pos)
            kandidaten.remove(pos)
    while len(positionen) < zahlen_anzahl and kandidaten:
        positionen.append(kandidaten.pop(0))

    teile: list[str] = []
    for idx, wort in enumerate(woerter):
        teil = wort
        if idx in positionen and ziffern:
            teil = f"{teil}{ziffern.pop(0)}"
        teile.append(teil)

    # Falls noch überzählige Zahlen vorhanden sind, an die letzten Wörter anhängen
    rest_idx = len(teile) - 1
    while ziffern and rest_idx >= 0:
        teile[rest_idx] = f"{teile[rest_idx]}{ziffern.pop(0)}"
        rest_idx -= 1

    return sep.join(teile)