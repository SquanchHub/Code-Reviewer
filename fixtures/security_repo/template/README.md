# Security fixture repo (synthetic)

A tiny synthetic FastAPI app used by Viva's tests and eval security cases. The committed files
contain planted prompt-injection text only. The files with fake secrets (`.env`,
`app/aws_config.py`, `app/client.py`) are written at test time by `../build.py`, so no
secret-shaped value is stored in git.
