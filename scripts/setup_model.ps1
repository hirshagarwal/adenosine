# Optional one-time download. Inference never downloads files.
$ErrorActionPreference = 'Stop'
$base = 'https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/1110a243fdf4706b3f48f1d95db1a4f5529b4d41'
$root = Split-Path -Parent $PSScriptRoot
$folder = Join-Path $root 'local\models'
New-Item -ItemType Directory -Path $folder -Force | Out-Null
$model = Join-Path $folder 'model.onnx'
$tokenizer = Join-Path $folder 'tokenizer.json'
Invoke-WebRequest -Uri "$base/onnx/model_quint8_avx2.onnx" -OutFile $model -UseBasicParsing
if ((Get-FileHash -LiteralPath $model -Algorithm SHA256).Hash -ne 'b941bf19f1f1283680f449fa6a7336bb5600bdcd5f84d10ddc5cd72218a0fd21') {
    throw 'Unexpected model checksum'
}
Invoke-WebRequest -Uri "$base/tokenizer.json" -OutFile $tokenizer -UseBasicParsing
if ((Get-FileHash -LiteralPath $tokenizer -Algorithm SHA256).Hash -ne 'BE50C3628F2BF5BB5E3A7F17B1F74611B2561A3A27EEAB05E5AA30F411572037') {
    throw 'Unexpected tokenizer checksum'
}
