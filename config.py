"""Application configuration loaded from environment variables."""

from functools import lru_cache
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Gemini API
    gemini_api_key: str = ""
    gemini_text_model: str = "gemini-3.5-flash-lite"
    gemini_image_model: str = "gemini-3.1-flash-image"

    # Image provider: "huggingface", "cloudflare", "pollinations", or "gemini"
    image_provider: str = "pollinations"
    image_style: str = "storybook_classic"
    pollinations_model: str = "flux"
    hf_token: str = ""
    hf_image_model: str = "black-forest-labs/FLUX.1-schnell"
    cloudflare_account_id: str = ""
    cloudflare_api_token: str = ""
    cloudflare_image_model: str = "@cf/black-forest-labs/flux-1-schnell"

    # Storage paths
    data_dir: Path = Path("/app/data")

    # KDP Image specs (8.5 x 11 in @ 300 DPI)
    kdp_image_width_px: int = 2550
    kdp_image_height_px: int = 3300
    kdp_dpi: int = 300

    # OpenCV binarization threshold (0-255)
    image_threshold: int = 180

    @property
    def books_dir(self) -> Path:
        return self.data_dir / "books"

    @property
    def images_dir(self) -> Path:
        return self.data_dir / "images"

    @property
    def pdfs_dir(self) -> Path:
        return self.data_dir / "pdfs"

    def ensure_dirs(self) -> None:
        self.books_dir.mkdir(parents=True, exist_ok=True)
        self.images_dir.mkdir(parents=True, exist_ok=True)
        self.pdfs_dir.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_dirs()
    return settings
