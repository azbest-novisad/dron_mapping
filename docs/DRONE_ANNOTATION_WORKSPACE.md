# Drone Annotation Workspace v3.2

Iz korena projekta pokrenite sledeću PowerShell komandu. Potrebni su Python sa instaliranim projektom i FFmpeg na PATH-u. Zamenite putanje svojim lokalnim ulazima i otvorite adresu koju server ispiše, podrazumevano `http://127.0.0.1:8766/`.

```powershell
.\.venv\Scripts\python.exe -m drone_mapping.camera_gis_preview --workspace --manifest "outputs\private\telemetry_manifest.json" --video "H:\AZBEST\flight.mp4" --objects "H:\AZBEST\buildings.geojson"
```

Ime MP4 fajla mora da se podudara sa poljem `source_filename` ako je navedeno u manifestu. `--objects` se može ponoviti za više lokalnih slojeva. GeoJSON koristi WGS 84 ako CRS nije naveden. Za drugi CRS koristite `--objects-crs`. Ako pored manifesta postoji `sync_report.json`, server ga učitava automatski.

## Lokalni ortofoto i GIS slojevi

Iz korena projekta instalirajte dodatak za raster. Ako promenljive `PROJ_LIB` ili `PROJ_DATA` upućuju na nekompatibilnu instalaciju PROJ-a, na primer onu iz PostGIS-a, uklonite ih iz trenutne PowerShell sesije pre pokretanja pregleda.

```powershell
.\.venv\Scripts\python.exe -m pip install -e '.[orthophoto]'
# Samo ako Rasterio prijavi nekompatibilan proj.db:
Remove-Item Env:PROJ_LIB, Env:PROJ_DATA -ErrorAction SilentlyContinue
```

- **GeoTIFF** (`.tif` ili `.tiff`). Dovoljan je `--basemap "H:\AZBEST\ortofoto.tif"`. Potrebni su ugrađeni geografski ili projektovani CRS i afina transformacija koja povezuje piksele sa tim CRS-om. Za velike rastere koristite interno popločan GeoTIFF sa internim pregledima.
- **PNG/JPEG sa world file-om.** Dodajte `--basemap "H:\AZBEST\ortofoto.png" --basemap-world-file "H:\AZBEST\ortofoto.pgw" --basemap-crs EPSG:32634`. World file ima šest redova sa decimalnom tačkom, redom A, D, B, E, C, F. C i F su koordinate centra gornjeg levog piksela. Navedite stvarni CRS, a ne CRS GeoJSON sloja po automatizmu.
- **PNG/JPEG sa eksplicitnim granicama.** Za nezakrenut raster sa severom gore dodajte `--basemap "H:\AZBEST\ortofoto.png" --basemap-crs OGC:CRS84 --basemap-bounds WEST SOUTH EAST NORTH` i zamenite oznake stvarnim spoljnim granicama piksela u decimalnim stepenima. Prihvaćen je i `EPSG:4326` uz isti redosled koordinata.

Podržane su 8-bitne slike u sivim tonovima, indeksiranoj paleti ili RGB/RGBA, sa geografskim obuhvatom bez prelaska antimeridijana. Server reprojektuje lokalnu sliku u WGS 84 i šalje samo tražene PNG pločice do 256 × 256 piksela. Nivo prikaza zavisi od zumiranja i izvorne rezolucije. Pregled radi na loopback adresi, bez mrežnih podloga. Izvorne rastere, GPS i OSM GeoJSON čuvajte u `H:\AZBEST` ili `outputs/private`.

U desnom panelu točkić zumira oko pokazivača, dugmad **+** i **−** oko centra, a prevlačenje pomera mapu. Najveće uvećanje prikazuje oko pola metra širine terena. **Fit all** obuhvata sve učitane podatke, **Fit flight** GPS tačke, a **Fit selected building** izabrani otisak. **Reset** vraća početni obuhvat i uključuje slojeve. Prekidači **Orthophoto**, **Buildings**, **Flight path** i **Camera direction** rade nezavisno. GPS oznake položaja ostaju vidljive kad se putanja sakrije. Bez ortofota mapa prikazuje dostupne vektorske slojeve.

Selektabilni otisci dolaze iz lokalnog OSM GeoJSON sloja (`Polygon` ili `MultiPolygon`). Prikazuju se izvorni `Feature.id` i postojeći GIS ID koji koriste anotacije. Za postojeće veze zadržite ime GeoJSON datoteke i izvorne identifikatore.

### Pilot Rokov potok

- Koristite `outputs/private/rokov_potok_0858_1s/telemetry_manifest.json` i originalni MP4 `DJI_0858 r potok.MP4` naveden u manifestu. Susedni `sync_report.json` učitava se automatski. U komandi prilagodite putanju do MP4 ako je na drugom disku.
- Za povezivanje pripremite lokalni GeoJSON `FeatureCollection` koji sadrži stvarne otiske zgrada za područje pilota kao `Polygon` ili `MultiPolygon`. Prstenovi moraju biti zatvoreni. Koristite stabilne `Feature.id` i zadržite ime sloja između sesija. Podrazumevane koordinate su longitude/latitude u WGS 84. Ako je GeoJSON zaista u drugom CRS-u, navedite njegov stvarni CRS sa `--objects-crs`.
- Za podlogu pripremite lokalni GeoTIFF koji pokriva područje pilota i sadrži CRS i afinu transformaciju.

Komanda za pilot sa primerima putanja. Prilagodite ih rasporedu svojih lokalnih datoteka.

```powershell
.\.venv\Scripts\python.exe -m drone_mapping.camera_gis_preview --workspace `
  --manifest "outputs\private\rokov_potok_0858_1s\telemetry_manifest.json" `
  --video "H:\AZBEST\DJI_0858 r potok.MP4" `
  --objects "H:\AZBEST\rokov_potok_buildings.geojson" `
  --basemap "H:\AZBEST\rokov_potok_ortofoto.tif"
```

Za proveru samog kadra pokrenite komandu sa `--workspace`, `--manifest` i `--video`. Poruke o nedostajućem rasteru i GeoJSON sloju tada su očekivane.

## Rad sa kadrom

Na širokom ekranu fotografija je levo, GIS mapa desno, a vremenska linija i lista anotacija su ispod njih. Klizač **Photo panel width** menja širinu fotografije. Na uskom ekranu paneli se prikazuju jedan ispod drugog. Upozorenje o sinhronizaciji je vidljivo iznad panela. Za GPS, orijentaciju i detalje izveštaja otvorite **Technical details**.

1. Izaberite kadar klizačem, dugmadima Previous i Next ili oznakom vremena na mapi.
2. Zumirajte točkićem oko pokazivača. Za pomeranje koristite **Pan**, srednji taster miša ili Shift i povlačenje. **Fit photo** prikazuje celu sliku, **1:1** prikazuje jedan piksel kadra po CSS pikselu, a **Reset view** vraća početni prikaz i isključuje režim pomeranja.
3. Prikaz počinje sa 90° suprotno od kazaljke na satu (oznaka 270°). Koristite **Rotate left**, **Rotate right** i **Reset rotation**. Reset vraća 270°. Smer prikaza ostaje izabran pri prelasku na sledeći kadar u istoj kartici. Položaji temena se čuvaju u originalnim pikselima.
4. Kliknite **New outline** da pređete iz pomeranja u crtanje, pa klikovima označite temena krova. **Save** zatvara, validira i trajno čuva konturu sa najmanje tri temena. Za pomeranje slike tokom crtanja držite Shift i povucite kadar. Poligon možete izabrati klikom ili iz liste **Outline**, pa povući istaknuto teme. U režimu uređivanja isto dugme **Save** validira i čuva izmene postojeće anotacije. **Undo** i **Redo** vraćaju izmene, a **Delete selected** uklanja izabrani poligon iz trenutne verzije kadra.
5. Po potrebi izaberite materijal i status pregleda. Vizuelna procena vlaknocementa ne potvrđuje prisustvo azbesta.
6. Izaberite zgradu na mapi. Proverite istaknuti poligon i njegov GIS identifikator. Kliknite **Propose map selection** ako je veza nesigurna ili **Confirm GIS link** ako ste je proverili. Anotacija može ostati i bez veze. Bez GeoJSON sloja sa poligonima zgrada, crtanje i čuvanje ostaju dostupni.
7. Kliknite **Save** ili pređite na drugi kadar. Pri prelasku, editor sačeka potvrdu upisa svih izmena. Za otvorenu konturu sa najmanje tri temena nudi završavanje i čuvanje ili ostanak na istom kadru. Ako upis ne uspe, trenutni kadar i izmene ostaju u editoru. Dok je upis u toku, dodatni zahtevi za promenu kadra se preskaču.
8. Kliknite **Reload saved annotations** ili se vratite na isti kadar nakon ponovnog pokretanja servera. Ako druga kartica u međuvremenu sačuva kadar, upis će biti odbijen uz poruku o konfliktu. Ponovno učitavanje traži potvrdu pre odbacivanja lokalnih izmena.

## Lokalno skladište i identitet

SQLite baza se nalazi u `outputs/annotation_workspace/annotations.sqlite3`, unutar direktorijuma koji Git ignoriše. Čuvajte MP4, GeoJSON sa privatnim lokacijama, telemetriju i rezervne kopije u ignorisanim privatnim direktorijumima. Za kopiranje baze ugasite server. Sačuvane izmene preživljavaju restart. Otvorena kontura i nesačuvane izmene postoje u kartici do upisa. Pregledač upozorava pri napuštanju stranice kada ima nesačuvanih izmena.

Anotacija ima sopstveni identifikator. Snimak se identifikuje SHA-256 sažetkom sadržaja MP4, a kadar traženim vremenom u milisekundama. Upis čuva i originalnu rezoluciju, položaje temena, vreme poslednje izmene i poreklo `local_operator`. Potvrđene anotacije iste GIS zgrade dele njen `roof_id` kroz sve kadrove. Zadržite ime GeoJSON fajla i koristite stabilno GeoJSON polje `Feature.id`. Kada ono nedostaje, identitet zavisi i od geometrije.

Statusi `draft`, `submitted`, `approved` i `needs_changes` su lokalne oznake pregleda. Aplikacija nema korisničke naloge ni autentifikaciju. Drugi procesi i korisnici sa pristupom računaru mogu koristiti lokalni server dok radi. Prikaz koristi lokalni sloj i telemetriju. Vreme označava poziciju traženu od FFmpeg, dok sinhronizacija sa GPS-om ostaje okvirna.
