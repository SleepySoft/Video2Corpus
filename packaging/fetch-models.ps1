param([Parameter(Mandatory = $true)][string]$Destination)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'fetch-asset.ps1')

$asr = Join-Path $Destination 'whisper-tiny'
$speechUrl = 'https://huggingface.co/Systran/faster-whisper-tiny/resolve/d90ca5fe260221311c53c58e660288d3deb8d356'
Get-Asset $asr 'model.bin' "$speechUrl/model.bin" 'dcb76c6586fc06cbdac6dd21f14cfd129cc4cdd9dce19bf4ffa62e59cbe6e6d1'
Get-Asset $asr 'tokenizer.json' "$speechUrl/tokenizer.json" 'fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab'
Get-Asset $asr 'config.json' "$speechUrl/config.json" 'a73a28cdfe1c43ccc7202fa333d1f89c202477271407ae9a7f19afa52039cac8'
Get-Asset $asr 'vocabulary.txt' "$speechUrl/vocabulary.txt" '34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913'
Get-Asset $asr 'README.md' "$speechUrl/README.md" '29fb8444a02c1f133ab7e538525aa478ff68845964f21cf42500842b0e4a7b20'
Get-Asset $asr 'LICENSE.txt' 'https://raw.githubusercontent.com/openai/whisper/v20240930/LICENSE' 'b5d65a59060e68c4ff940e1eddfa6f94b2d68fdf58ed7f4dd57721c997e35e9d'

$mt = Join-Path $Destination 'm2m100-int8'
$translationUrl = 'https://huggingface.co/gn64/M2M100_418M_CTranslate2/resolve/18e406c615ef2991fa74d53734bf66b0a6b10cb4'
Get-Asset $mt 'model.bin' "$translationUrl/model.bin" 'a1826980fc5c037e69c7ac94fcb56c03001a66f380eb71863cc0a3879e71421b'
Get-Asset $mt 'sentencepiece.bpe.model' "$translationUrl/sentencepiece.bpe.model" 'd8f7c76ed2a5e0822be39f0a4f95a55eb19c78f4593ce609e2edbc2aea4d380a'
Get-Asset $mt 'config.json' "$translationUrl/config.json" '8f6496adfc930cbfecbe8281112197705c488fab47d34b4829b06d7f478909af'
Get-Asset $mt 'shared_vocabulary.json' "$translationUrl/shared_vocabulary.json" '7eb5d0ff184c6095c7c10f9911c0aea492250abd12854f9c3d787c64b1c6397e'
Get-Asset $mt 'README.md' "$translationUrl/README.md" '65f2c478ba5de327aea45cca1ca745118405167ff0690f4fa27ebec179546d99'
Get-Asset $mt 'UPSTREAM.md' 'https://huggingface.co/facebook/m2m100_418M/raw/55c2e61bbf05dfb8d7abccdc3fae6fc8512fd636/README.md' '1fd660f130aedc5ecf1796b47ab47d43d3c4b36541f5387b7adb3df75cb5dfdb'
Get-Asset $mt 'LICENSE.txt' 'https://raw.githubusercontent.com/facebookresearch/fairseq/v0.12.2/LICENSE' '52412d7bc7ce4157ea628bbaacb8829e0a9cb3c58f57f99176126bc8cf2bfc85'
