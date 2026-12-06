#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENDOR_DIR="$ROOT_DIR/vendor_repos"
ENGINES_DIR="$ROOT_DIR/engines"
DB_DIR="$ROOT_DIR/calculadora/db"

mkdir -p "$VENDOR_DIR" "$ENGINES_DIR" "$DB_DIR"

echo "=== 1/4 Clonando/atualizando repositórios oficiais da RFB ==="
for repo in calculadora-rtc-regime-regular calculadora-rtc-simples-nacional calculadora-rtc-gerador-danfse; do
  if [ -d "$VENDOR_DIR/$repo/.git" ]; then
    echo "Atualizando $repo..."
    git -C "$VENDOR_DIR/$repo" pull --ff-only
  else
    echo "Clonando $repo..."
    git clone --depth 1 "https://github.com/ReceitaFederal/${repo}.git" "$VENDOR_DIR/$repo"
  fi
done

echo "=== 2/4 Gerando banco SQLite oficial via Flyway (Regime Regular) ==="
cd "$VENDOR_DIR/calculadora-rtc-regime-regular"
mkdir -p ./calculadora/db
chmod +x ./mvnw
./mvnw flyway:migrate -Dflyway.configFiles=./flyway/flyway-pro.conf --batch-mode --errors
cp -f ./calculadora/db/calculadora-pro.db "$DB_DIR/calculadora-pro.db"

echo "=== 3/4 Compilando Regime Regular e Simples Nacional (Java 25) ==="
./mvnw clean package -DskipTests
REG_JAR=$(find ./target -maxdepth 1 -name "*.jar" ! -name "*.original" | head -n 1)
cp -f "$REG_JAR" "$ENGINES_DIR/api-regime-geral.jar"

cd "$VENDOR_DIR/calculadora-rtc-simples-nacional"
chmod +x ./mvnw
./mvnw clean package -DskipTests
SIM_JAR=$(find ./target -maxdepth 1 -name "*.jar" ! -name "*.original" | head -n 1)
cp -f "$SIM_JAR" "$ENGINES_DIR/api-simples-nacional.jar"

echo "=== 4/4 Compilando Gerador DANFSe (Go) ==="
cd "$VENDOR_DIR/calculadora-rtc-gerador-danfse"
python3 -c 'from pathlib import Path; p=Path("cmd/danfse/main.go"); t=p.read_text(); p.write_text(t.replace("Addr:              \":\" + port,", "Addr:              os.Getenv(\"SERVER_HOST\") + \":\" + port,"))'
CGO_ENABLED=0 go build -o "$ENGINES_DIR/danfse" ./cmd/danfse

echo "=== Concluído! Arquivos prontos em engines/ e calculadora/db/ ==="
ls -lh "$ENGINES_DIR" "$DB_DIR"
