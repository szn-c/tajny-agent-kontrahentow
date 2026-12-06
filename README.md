# TAK – Tajny Agent Kontrahentów

Minimalistyczne narzędzie desktopowe dla branży budowlanej (Generalne Wykonawstwo) do wyszukiwania podwykonawców, prowadzenia wspólnej bazy i historii współpracy oraz deterministycznej automatyzacji zapytań ofertowych (RFQ).

## Główne funkcje

1. **Baza Kontrahentów (`SQLite`) i Wyszukiwarka (`branża × zakres × region`)**
   - Wspólna międzyprojektowa baza firm, kontaktów, ocen oraz pełnej historii wysłanych zapytań i złożonych ofert.
   - Kolejka kwarantanny, import/eksport CSV i XLSX oraz generator 100% anonimowych zapytań rynkowych dla Google / LLM.
2. **Weryfikacja KRS i Białej Listy VAT (wyłącznie po NIP/KRS)**
   - Pobieranie statusu VAT (`wykazpodatnikowvat.mf.gov.pl`) oraz odpisu aktualnego KRS (`api-krs.ms.gov.pl`), w tym sposobu reprezentacji i kodów PKD, z lokalnym cache 24h.
   - Moduł sieciowy nigdy nie przyjmuje ani nie wysyła żadnych danych dotyczących przetargu.
3. **Rdzeń deterministyczny RFQ (0 tokenów LLM)**
   - Odczyt plików `.msg` (binarny CFBF bez zależności od COM Outlooka) i `.eml`.
   - Audyt wysyłek z obsługą trybu projektu `bez NDA` (domyślny, 1-etapowy) oraz `NDA` (2-etapowy).
   - Atomowy zapis do `Rejestr_RFQ.xlsx` (kontrola blokady `~$...`, grupowanie pakietami, zachowanie formuł i `autoFilter`, pełny `release-check` ZIP/XML).
   - Masowa aktualizacja terminów w szablonach `.docx` oraz generowanie gotowych szkiców `.eml`.
4. **Opcjonalny moduł NDA i bramka reprezentacji (`requires_nda = true`)**
   - Weryfikacja podpisów elektronicznych PDF (PAdES / CMS PKCS#7 wraz z kodowaniem BER o nieokreślonej długości).
   - Archiwizacja zwrotek `RRRR-MM-DD_NDA_<Firma>.pdf`, odczyt KRS/NIP/REGON, checklista `art. 104 KC` i odblokowanie Etapu 2.

## Uruchomienie na Windows (bez uprawnień administratora)

### Opcja A – Gotowa paczka portable (`TAK.exe`)
1. Pobierz `TAK-windows-portable.zip` (z zakładki *Actions* / *Releases* na GitHub).
2. Przed rozpakowaniem kliknij prawym przyciskiem na pobrany plik `.zip` → **Właściwości** → zaznacz **Odblokuj** → **OK** (usuwa blokadę *Mark of the Web* na niepodpisanym `.exe`), a następnie rozpakuj archiwum.
3. Uruchom `TAK.exe` – aplikacja wystartuje lokalny serwer na `127.0.0.1` i otworzy okno w Edge lub Chrome (`--app`). Jeśli Windows SmartScreen wyświetli komunikat mimo odblokowania archiwum (ponieważ `TAK.exe` nie jest podpisany komercyjnym certyfikatem Code Signing), wybierz **Więcej informacji** → **Uruchom mimo to**.
4. Log diagnostyczny zapisywany jest w `data/tak.log`.

### Opcja B – Uruchomienie z kodu (`Uruchom_TAK.bat`)
Wymagany Python 3.12+ (zainstalowany bez uprawnień admina):
1. Kliknij dwukrotnie `Uruchom_TAK.bat`.
2. Skrypt utworzy lokalne środowisko `.venv` i otworzy aplikację.

## Środowisko deweloperskie i testy

```bash
python -m pip install -e ".[dev]"
ruff check src tests
pytest -v
python -m tak.launcher
```