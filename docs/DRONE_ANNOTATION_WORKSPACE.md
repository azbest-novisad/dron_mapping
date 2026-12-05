# Drone Annotation Workspace v3.3

Iz korena projekta pokrenite sledeću PowerShell komandu. Potrebni su Python sa instaliranim projektom i FFmpeg na PATH-u. Zamenite putanje svojim lokalnim ulazima i otvorite adresu koju server ispiše, podrazumevano `http://127.0.0.1:8766/`.

```powershell
.\.venv\Scripts\python.exe -m drone_mapping.camera_gis_preview --workspace --manifest "outputs\private\telemetry_manifest.json" --video "H:\AZBEST\flight.mp4" --objects "H:\AZBEST\buildings.geojson"
```

Ime MP4 fajla mora da se podudara sa poljem `source_filename` ako je navedeno u manifestu. `--objects` se može ponoviti za više lokalnih slojeva. GeoJSON koristi WGS 84 ako CRS nije naveden. Za drugi CRS koristite `--objects-crs`. Ako pored manifesta postoji `sync_report.json`, server ga učitava automatski.

### Provera videa, GIS-a i povezivanja

1. Otvorite **Play or seek video** i premotajte video u plejeru. Telemetrija i editor biraju najbliže vreme iz manifesta. Donji timeline i dugmad **Previous** i **Next** iznad platna biraju precizne korake iz manifesta. Ako čuvanje anotacija ne uspe, proverite poruku i ponovite upis pre prelaska na drugi kadar.
2. Proverite brojeve **OSM / MANUAL / IMPORTED** i poruke pored mape. **Fit GIS objects** prikazuje uključene vektorske slojeve, **Fit flight** putanju, a **Fit selected** izabranu geometriju. Zumirajte i pomerite mapu pa kliknite poligon. GeoJSON slojevi sa različitim CRS-ovima mogu imati pojedinačni deklarisani CRS u svojim datotekama. `--objects-crs` primenjuje isti CRS na sve GeoJSON ulaze.
3. Izaberite sačuvan **Outline**, zatim GIS objekat. U delu za povezivanje proverite kanonski ID ili ponudu za kreiranje, unesite operatera i potvrdite vezu. Ako su prikazani drugi kanonski kandidati, proverite ih pre kreiranja zasebnog identiteta. **Change link** i **Unlink** beleže istoriju veze.
4. U **Import Google Earth file** izaberite lokalni KML/KMZ i kliknite **Preview import**. Proverite brojeve i prijavljene nevalidne zapise. Unesite operatera i kliknite **Confirm import**. Mapa i lista izvora osvežavaju se u istoj kartici.

**Selected annotation** koristi iste oznake `#01`, `#02` kao platno i lista poligona. **Full identifiers** prikazuje kopirljive identifikatore. Za promenu postojeće konture kliknite **Edit polygon**, pomerite teme i koristite **Undo**, **Redo**, **Save** ili **Cancel edit**. Ako upis ne odgovori za osam sekundi, kadar i lokalne izmene ostaju otvoreni. Ponovite upis ili proverite sačuvanu verziju ako je server možda primio prethodni zahtev.

**Video-linked** i **Verified evidence** su dodatni filteri nad izvorima. Oznake **V** i **E** mogu se pojaviti zajedno. Mapa po kanonskom objektu prikazuje jednu geometriju od trenutno uključenih izvora. Prednost imaju ručni otisak, OSM otisak, uvezeni poligon, pa uvezena linija ili tačka. Ostali izvori dostupni su u detaljima inventarskih veza. Filteri menjaju samo prikaz.

### Arhiviranje i oporavak GIS zapisa

U **Import history and recovery** izaberite batch po nazivu izvora, vremenu, broju zapisa i punom ID-ju. **Preview undo** pokazuje tačne zapise i zavisnosti pre potvrde. **Delete selected GIS record** radi istu proveru za odabrani ručni ili uvezeni izvor. Upišite operatera i potvrdite tek posle pregleda. **Preview restore** vraća pojedinačni arhivirani zapis, a **Preview restore batch** vraća zapise arhivirane zajedno iz tog batch-a.

Aktivne video-veze, drugi aktivni izvori, dokazi i naknadne revizije mogu blokirati poništavanje. Ispravite ili raskinite video-vezu u njenom kadru, ili evidentirajte pregledanu korekciju kao novu reviziju izvora. Batch koji je menjao postojeći zapis zahteva zasebnu korekciju. Oporavak menja vidljivost izvora, uz očuvanje originalnog uvoza, UUID-a i istorije.

Migracija `gis_recovery_v1` dodaje tabele za batch-eve, njihove revizije i arhivirane izvore. Baza se kopira SQLite backup mehanizmom pre migracije i kopija prolazi `PRAGMA integrity_check`.

Kada browser prijavi problem sa dekodiranjem, napravite lokalnu kompatibilnu kopiju uz isti vremenski raspored i prosledite je preko `--preview-video`. `--video` i dalje bira original za izvlačenje kadrova i identitet postojećih anotacija.

```powershell
ffmpeg -n -i "H:\AZBEST\DJI_0858 r potok.MP4" -map 0:v:0 -an -c:v libx264 -pix_fmt yuv420p -fps_mode passthrough -movflags +faststart "outputs\private\dji_preview.mp4"
```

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

## Uvoz Google Earth inventara

Pokrenite pregled iz korena projekta. Koristite privatnu lokalnu kopiju izvornog KML-a ili KMZ-a. Opcioni `--objects` učitava OSM sloj za predloge duplikata. Ručne geometrije i ranije uvezeni zapisi čitaju se iz iste baze koju koristi `--workspace`.

```powershell
.\.venv\Scripts\python.exe -m drone_mapping.inventory_sources "outputs\private\Azbest.kml"
```

Pregled ispisuje broj tačaka, linija i poligona, nevalidne zapise po rednom broju Placemark-a i moguće duplikate. Broj geometrija unutar MultiGeometry može biti veći od broja Placemark-a. Predlozi se zasnivaju na preseku učitanih geometrija. Za mrežne reference iz KML-a potreban je lokalno sačuvan izvor sa samim Placemark zapisima.

Posle pregleda prosledite isti ulaz i token iz polja `token` uz oznaku operatera. Iste opcije `--source-key`, `--objects` i `--update` koristite pri pregledu i potvrdi.

```powershell
.\.venv\Scripts\python.exe -m drone_mapping.inventory_sources "outputs\private\Azbest.kml" --operator "Operater" --apply "<token>"
```

Ponovljeni import istog sadržaja je idempotentan. Za novu verziju izvora dodajte `--update` i ponovite pregled. Podrazumevani ključ izvora je ime datoteke bez obzira na velika i mala slova. Za različite izvore sa istim imenom, ili za izvor koji će se preimenovati ili promeniti format, koristite stalan `--source-key` od prvog pregleda. Placemark bez ID-ja se uparuje preko dokumenta, fascikle, naziva i geometrije. Dvosmislene izmene traže sređivanje izvornog dokumenta. Zapisi koji nedostaju u novoj verziji ostaju dostupni radi postojećih veza. Posle potvrde osvežite stranicu workspace-a.

U GIS panelu uključite **OSM**, **MANUAL** ili **IMPORTED** za prikaz slojeva. Odaberite uvezeni zapis na mapi ili iz liste **Google Earth record**, pa otvorite **Inventory associations**. Izaberite kandidata ili upotrebite **Associate another source** i odaberite drugi objekat sa mape. Unesite operatera i sačuvajte asocijaciju. Dugme za povezanu OSM ili ručnu geometriju bira taj poligon za sledeću vezu sa krovom i zadržava Google Earth zapis kao izvornu referencu. **Propose map selection** ili **Confirm GIS link** primenjuje izbor na video-anotaciju. Uvezeni zapis nosi oznaku `unreviewed` ili `invalid`. Nazivi i opisi iz izvora ostaju evidencija iz izvornog dokumenta.

Migracija pri otvaranju privatne baze dodaje `earth_sources`, `earth_object_revisions`, `inventory_members` i `inventory_link_audit`. Čuva izvorne bajtove svake prihvaćene verzije i koristi postojeće tabele anotacija i revizija za video-veze. Sistem čuva sve u `outputs/annotation_workspace/annotations.sqlite3`. KML/KMZ ulaze i rezervne kopije držite u privatnom direktorijumu.

Čitač prihvata lokalne KML 2.2 dokumente do 32 MiB, do 10.000 Placemark-a i KMZ sa do 256 članova i 64 MiB deklarisanog ukupnog raspakovanog sadržaja. Ograničen je i odnos kompresije po članu. Arhiva se čita u memoriji. Prikaz i poređenje koriste 2D longitude/latitude; izvorne visine i XML ostaju u bazi. Pregled kandidata koristi do 20 prostorno presečenih zapisa po indeksu. Ako su oba izvora već u različitim kanonskim grupama, upis prijavljuje konflikt.

## Kanonski inventar i interni izvoz

Workspace koristi postojeću privatnu bazu i tabelu `inventory_members` kao jedinu trenutnu vezu izvornog i kanonskog identiteta. Migracija `national_inventory_v1` dopunjuje postojeće kanonske ID-jeve zapisima objekata, a ručne i Google Earth zapise indeksira uz reference na njihove izvorne revizije. OSM koristi postojeći GIS sažetak i izvorni Feature ID. Sirovi OSM atributi iz lokalnog sloja čuvaju se privatno kada se izvor upotrebi u inventaru. Postojeći kadrovi i GIS revizije ostaju izvorne tabele. Pri prvom otvaranju postojeće baze SQLite backup sa proverom integriteta ide u privatni poddirektorijum `backups`. Greška pri backup-u prekida migraciju.

Interna Python klasa `drone_mapping.national_inventory.Inventory` radi nad postojećim `WorkspaceStorage`. Operater koristi `create`, `attach`, `detach` i `attach_drone_annotation` za eksplicitne izvore, `review_queue` za predloge i `sections` za krovne celine. `merge` zadržava oba UUID-a i usmerava spojeni identitet na aktivni. `rollback_merge` vraća veze ako su one i dalje u očekivanom stanju. Krovne celine, dokazi i izvorne reference zadržavaju prvobitnog vlasnika, pa se mogu jednoznačno prikazati nakon poništavanja.

Dokaze dodajte sa `evidence`. Dokumenti i fotografije upisuju lokalnu putanju i SHA-256, pa se fajlovi čuvaju u privatnom prostoru poput `data/private`. Za nalaz prvo pregledajte i prihvatite laboratorijski izveštaj sa `review_evidence`, pa evidentirajte uzorak i njegov nalaz sa `lab_sample`. Status materijala važi za krovnu celinu. `not_detected_in_sample` opisuje rezultat uzorka. Evidentiranje laboratorijskog nalaza, prihvatanje dokaza, moderacija prijave i odobrenje objave imaju odvojene zapise u auditu.

Građanske prijave ostaju privatne i odvojene od kanonskih zapisa. Lokalni pozivalac prosleđuje listu ovlašćenih identiteta u `Inventory(storage, moderators={...})` na osnovu poverljivog operativnog konteksta. Model proverava taj spisak i zabranu samoodobravanja. Za portal su potrebni stvarna autentifikacija, kontrola pristupa i bezbedan prijem priloga. U modelu postoje ograničenje brzine po identitetu, provera identičnog sadržaja, prijave zloupotrebe i istorija odluka.

`public_projection()` vraća interni JSON-kompatibilan pogled tek uz posebnu odluku `publication(..., "approved", ..., visible=True)`. Izvoz sadrži kanonski ID, tip objekta i status materijala po krovnoj celini. Izmenjen zapis traži ponovnu odluku o objavi. Precizne lokacije, slobodan tekst, kontakti, putanje i prilozi ostaju privatni. Workspace nema javne endpointe za prijave, moderaciju ili izvoz.

## Rad sa kadrom

### Lokalni GIS Object Editor

U režimu `--workspace`, **Select building** omogućava izbor uvezenog ili lokalnog objekta na mapi. Lista **Local object** obuhvata i zapise koji čekaju lociranje. Zadržite pokazivač nad identifikatorom ili nad poligonom za pun GIS ID i izvor.

Izaberite **Add building**, unesite operatera i tip objekta pa klikovima postavite temena. Povucite teme da ga pomerite ili prevucite mapu između temena. **Undo** i **Redo** vraćaju korake crtanja i pomeranja, **Save** zatvara i čuva poligon, a **Cancel** odbacuje nacrt. Za naknadnu izmenu izaberite objekat i kliknite **Edit local building**.

Bez georeferenciranog rastera poligon se čuva kao `approximate`. **Save location pending** čuva zapis bez koordinata. Za `orthophoto_traced` nacrtajte poligon unutar učitanog rastera. Za `independently_verified` upišite i izvor nezavisne provere. Oznaka opisuje poreklo i proveru geometrije koju je zabeležio operater.

Izaberite lokalni ili uvezeni objekat pre nego što upotrebite **Propose map selection** ili **Confirm GIS link** na anotaciji krova. Promena ili uklanjanje veze beleže prethodnu i novu referencu pri čuvanju anotacije. Položaj drona služi kao orijentir.

Lokalni objekti imaju `local:<UUID>` i čuvaju se sa istorijom u tabeli `gis_object_revisions`. Promene veza su u tabeli `gis_link_revisions` iste privatne SQLite baze. Izvorni GeoJSON ostaje netaknut.

Na širokom ekranu fotografija je levo, GIS mapa desno, a vremenska linija i lista anotacija su ispod njih. Klizač **Photo panel width** menja širinu fotografije. Na uskom ekranu paneli se prikazuju jedan ispod drugog. Upozorenje o sinhronizaciji je vidljivo iznad panela. Za GPS, orijentaciju i detalje izveštaja otvorite **Technical details**.

1. Izaberite kadar klizačem, dugmadima Previous i Next ili oznakom vremena na mapi.
2. Zumirajte točkićem oko pokazivača. Za pomeranje koristite **Pan**, srednji taster miša ili Shift i povlačenje. **Fit photo** prikazuje celu sliku, **1:1** prikazuje jedan piksel kadra po CSS pikselu, a **Reset view** vraća početni prikaz i isključuje režim pomeranja.
3. Prikaz počinje sa 90° suprotno od kazaljke na satu (oznaka 270°). Koristite **Rotate left**, **Rotate right** i **Reset rotation**. Reset vraća 270°. Smer prikaza ostaje izabran pri prelasku na sledeći kadar u istoj kartici. Položaji temena se čuvaju u originalnim pikselima.
4. Kliknite **New outline** da pređete iz pomeranja u crtanje, pa klikovima označite temena krova. **Save** zatvara, validira i trajno čuva konturu sa najmanje tri temena. Za pomeranje slike tokom crtanja držite Shift i povucite kadar. Poligon izaberite klikom ili iz liste **Outline**, kliknite **Edit polygon**, pa povucite teme. U režimu uređivanja isto dugme **Save** validira i čuva izmene postojeće anotacije. **Undo** i **Redo** vraćaju izmene, a **Delete selected** uklanja izabrani poligon iz trenutne verzije kadra.
5. Po potrebi izaberite materijal i status pregleda. Vizuelna procena vlaknocementa ne potvrđuje prisustvo azbesta.
6. Izaberite zgradu na mapi. Proverite istaknuti poligon i njegov GIS identifikator. Kliknite **Propose map selection** ako je veza nesigurna ili **Confirm GIS link** ako ste je proverili. Anotacija može ostati i bez veze. Bez GeoJSON sloja sa poligonima zgrada, crtanje i čuvanje ostaju dostupni.
7. Kliknite **Save** ili pređite na drugi kadar. Pri prelasku, editor sačeka potvrdu upisa svih izmena. Za otvorenu konturu sa najmanje tri temena nudi završavanje i čuvanje ili ostanak na istom kadru. Ako upis ne uspe, trenutni kadar i izmene ostaju u editoru. Dok je upis u toku, dodatni zahtevi za promenu kadra se preskaču.
8. Kliknite **Reload saved annotations** ili se vratite na isti kadar nakon ponovnog pokretanja servera. Ako druga kartica u međuvremenu sačuva kadar, upis će biti odbijen uz poruku o konfliktu. Ponovno učitavanje traži potvrdu pre odbacivanja lokalnih izmena.

## Lokalno skladište i identitet

SQLite baza se nalazi u `outputs/annotation_workspace/annotations.sqlite3`, unutar direktorijuma koji Git ignoriše. Čuvajte MP4, GeoJSON sa privatnim lokacijama, telemetriju i rezervne kopije u ignorisanim privatnim direktorijumima. Za kopiranje baze ugasite server. Sačuvane izmene preživljavaju restart. Otvorena kontura i nesačuvane izmene postoje u kartici do upisa. Pregledač upozorava pri napuštanju stranice kada ima nesačuvanih izmena.

Anotacija ima sopstveni identifikator. Snimak se identifikuje SHA-256 sažetkom sadržaja MP4, a kadar traženim vremenom u milisekundama. Upis čuva i originalnu rezoluciju, položaje temena, vreme poslednje izmene i poreklo `local_operator`. Potvrđene anotacije iste GIS zgrade dele njen `roof_id` kroz sve kadrove. Zadržite ime GeoJSON fajla i koristite stabilno GeoJSON polje `Feature.id`. Kada ono nedostaje, identitet zavisi i od geometrije.

Statusi `draft`, `submitted`, `approved` i `needs_changes` su lokalne oznake pregleda. Aplikacija nema korisničke naloge ni autentifikaciju. Drugi procesi i korisnici sa pristupom računaru mogu koristiti lokalni server dok radi. Prikaz koristi lokalni sloj i telemetriju. Vreme označava poziciju traženu od FFmpeg, dok sinhronizacija sa GPS-om ostaje okvirna.
