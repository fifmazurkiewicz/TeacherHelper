#!/usr/bin/env bash
# Sprawdzenie sekretów w staged zmianach — uruchom przed KAŻDYM commitem (AGENTS.md).
# Bez instalowania czegokolwiek: używa git + grep; gitleaks tylko jeśli już jest w PATH.
# Nigdy nie wypisuje wartości — tylko plik, numer linii i nazwę reguły.
# Wyjątek dla znanej atrapy: komentarz `check-secrets:allow` w tej samej linii.
# Kod wyjścia: 0 czysto, 1 trafienie (nie commituj), 2 błąd uruchomienia.
set -u
export LC_ALL=C

git rev-parse --git-dir >/dev/null 2>&1 || { echo "check-secrets: nie jest repozytorium git" >&2; exit 2; }
hits=0

# (a) Pliki, których nie wolno commitować: .env*, klucze, certyfikaty, dumpy, nagrania.
while IFS= read -r path; do
  base=${path##*/}
  case "$base" in
    .env.example | .env.required) continue ;;
    .env | .env.* | *.env) why="plik .env*" ;;
    *.pem | *.key | *.p12 | *.pfx | *.jks | *.keystore | *.crt | *.cer | id_rsa* | id_ed25519*) why="klucz lub certyfikat" ;;
    *.dump | *.sqlite | *.sqlite3 | *.db | *.sql.gz | *.bak) why="dump lub baza" ;;
    *.wav | *.mp3 | *.m4a | *.ogg | *.opus | *.flac | *.webm | *.mp4 | *.mov) why="nagranie" ;;
    *) continue ;;
  esac
  echo "check-secrets: $path — $why (nie commituj)" >&2
  hits=1
done < <(git diff --cached --name-only --diff-filter=ACMR)

# (b) gitleaks, jeśli jest dostępny.
if command -v gitleaks >/dev/null 2>&1; then
  if ! gitleaks git --staged --redact --no-banner >/dev/null 2>&1 \
    && ! gitleaks protect --staged --redact --no-banner >/dev/null 2>&1; then
    echo "check-secrets: gitleaks zgłosił trafienie w staged zmianach (uruchom: gitleaks git --staged --redact)" >&2
    hits=1
  fi
fi

# (c) Wzorce na dodanych liniach `git diff --cached` (zawsze, także gdy jest gitleaks).
added=$(git diff --cached -U0 --no-color --diff-filter=ACMR -- . ':(exclude)scripts/check-secrets.sh' |
  awk '
    /^\+\+\+ b\// { file = substr($0, 7); next }
    /^@@/ { match($0, /\+[0-9]+/); line = substr($0, RSTART + 1, RLENGTH - 1) - 1; next }
    /^\+/ { line++; print file "\t" line "\t" substr($0, 2) }
  ' | grep -v 'check-secrets:allow')

scan() { # $1 nazwa reguły, $2 wzorzec ERE; $3 = "placeholders": pomiń atrapy w treści linii
  local found
  found=$(printf '%s\n' "$added" | grep -E -i -e "$2" |
    if [ "${3:-}" = placeholders ]; then
      awk -F'\t' '{ v = tolower($3) } v !~ /test|fake|dummy|example|changeme|placeholder|your[-_]|xxx|\*\*\*|environ|getenv|settings\./'
    else cat; fi | cut -f1,2 | sort -u)
  [ -z "$found" ] && return 0
  while IFS=$'\t' read -r file line; do
    echo "check-secrets: $file:$line — $1 (wartość ukryta; usuń sekret, nie commituj)" >&2
  done <<<"$found"
  hits=1
}

scan "klucz OpenRouter/Anthropic" 'sk-(or|ant)-[A-Za-z0-9_-]{10,}'
scan "klucz sk-" 'sk-[A-Za-z0-9]{20,}'
scan "klucz Langfuse" '[ps]k-lf-[0-9A-Za-z-]{8,}'
scan "klucz Google" 'AIza[0-9A-Za-z_-]{30,}'
scan "klucz AWS" 'AKIA[0-9A-Z]{16}'
scan "token GitHub" '(gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{20,})'
scan "klucz ElevenLabs" '(sk_[0-9a-f]{32,}|xi-api-key[\"'"'"' ]*[:=][\"'"'"' ]*[0-9A-Za-z]{16,})'
scan "klucz prywatny PEM" '-----BEGIN [A-Z ]*PRIVATE KEY-----'
# Przypisania z niepustą wartością (Cohere itp.); atrapy: test/fake/dummy/example/changeme/xxx/<…>/${…}.
scan "przypisanie sekretu" \
  '[A-Za-z0-9_]*(API_?KEY|SECRET|PASSWORD|PASSWD|TOKEN)[A-Za-z0-9_]*[\"'"'"']?[ ]*[=:][ ]*[\"'"'"']?[^ \"'"'"'$<{(#,;)`]{8,}' placeholders

if [ "$hits" -ne 0 ]; then
  echo "check-secrets: NIE commituj. Usuń sekret ze zmian (git restore --staged <plik>) i zgłoś koordynatorowi bez wypisywania wartości; wyciekły sekret należy unieważnić." >&2
  exit 1
fi
echo "check-secrets: OK (brak trafień w staged zmianach)"
