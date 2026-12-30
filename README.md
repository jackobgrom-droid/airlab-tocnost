# Air Lab – točnost napovedi

Vsako uro GitHub Actions zažene `collect.py`:

- **meritve**: zadnja meritev za vsak kraj (ARSO, za Cormons OSMER FVG) → `data/obs-LLLL-MM.csv`
- **napovedi**: enkrat na dan (prvi zagon po 6:00 po našem) napovedi za naslednje 3 dni iz modelov
  Open-Meteo (privzeto), ECMWF IFS, DWD ICON in GeoSphere 1 km → `data/fc-LLLL-MM.csv`
- **primerjava**: napake za dneve, ki so že izmerjeni → `results.json`

Kraji in postaje so v `places.json`. Napovedi so za koordinate postaje, da je primerjava pravična.

Kako se računa:

- najnižja in najvišja temperatura ter največji sunek: iz urnih meritev lokalnega dne (dan šteje, če manjka največ 4 ure)
- padavine: od 7:00 do 7:00 po našem (ARSO: dve 12-urni vsoti ob 06 in 18 UTC; OSMER: vsota urnih)
- v `results.json`: povprečna napaka (MAE) in pristranskost (bias, + pomeni preveč) za Tmax, Tmin in sunke ter
  delež dni, ko je model pravilno napovedal dež (≥ 1 mm) ali suho; ločeno za 1, 2 in 3 dni vnaprej, za zadnjih 30 dni in za vse

Ročni zagon: zavihek **Actions → Zbiranje napovedi in meritev → Run workflow**.
