"""Ozon SEO pipeline (dry run, opt-in; owner 2026-12-19, Ozon_SEO_Kit).

Product facts -> local query retrieval -> field decisions in code -> Haiku only for Russian copy -> status and
change lists enforced in code. Nothing here writes to Ozon, imports, or changes stock, price, category, brand or
variants. The production content job (improve_content.py) is not touched.

Entry point: python -m seo_pipeline --help
"""

PIPELINE_VERSION = "seo-1.0"
PROMPT_VERSION = "copy-2"
SUPPORTED_RULES_VERSION = "2.0"
