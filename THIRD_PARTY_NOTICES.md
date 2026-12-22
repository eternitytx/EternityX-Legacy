# Third-party notices

## Included graphics

EternityX Studio uses [Lucide](https://lucide.dev/) icons, including icons derived from [Feather](https://feathericons.com/). The original ISC and MIT notices, copyright lines and list of derived icons are retained in [studio/index.html](studio/index.html). Preserve those notices when distributing the graphics.

## Downloaded separately

- Python runtime dependencies and versions are listed in [requirements.lock](requirements.lock). The native runtime uses llama-cpp-python. See each installed distribution for its own license and notices.
- The launchers fetch [BGE-small-zh-v1.5](https://huggingface.co/BAAI/bge-small-zh-v1.5) in the [CompendiumLabs GGUF conversion](https://huggingface.co/CompendiumLabs/bge-small-zh-v1.5-gguf/tree/5bf683e6a1bd454bbb60ba051088c50731d63fcb). The pinned revision and checksum are in [scripts/prepare_model.py](scripts/prepare_model.py).
- The Mac launcher downloads [uv](https://github.com/astral-sh/uv) and a managed CPython runtime. The Docker build uses the [Python base image](https://hub.docker.com/_/python) and Debian packages.

The source archive contains no model weights, Python runtime or container image. Review their individual terms before redistributing installed environments or images. External services and client applications have their own terms.
