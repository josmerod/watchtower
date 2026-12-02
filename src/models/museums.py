import uuid
from datetime import datetime

from pydantic import ConfigDict, Field

# Assuming TimestampedModel is defined in src.models.base
from src.models.base import TimestampedModel
from src.utils.datetime_utils import utc_now


class VirtualMuseumModel(TimestampedModel):  # Ensure this class correctly inherits from the imported TimestampedModel
    id: uuid.UUID = Field(default_factory=uuid.uuid4)  # type: ignore[assignment]  # pydantic permits narrowing the base's str id
    name: str
    description: str | None = None
    website_url: str | None = None
    virtual_tour_url: str | None = None
    country_label: str | None = None  # Label for the country
    city_label: str | None = None  # Label for the city
    main_subject_label: str | None = None  # Label for the main subject
    image_url: str | None = None
    wikidata_url: str | None = None  # Link to the Wikidata item
    latitude: float | None = None
    longitude: float | None = None
    data_source: str = "Wikidata"
    retrieved_at: datetime = Field(default_factory=utc_now)

    model_config = ConfigDict(from_attributes=True, collection_name="virtual_museums")

    def __hash__(self):
        # Using a combination of fields that are likely to be unique
        # and immutable or less frequently changed.
        # id should be sufficient if always present and unique.
        return hash(self.id)

    def __eq__(self, other):
        if not isinstance(other, VirtualMuseumModel):
            return NotImplemented
        return self.id == other.id

    @classmethod
    async def get_by_name(cls, name: str):
        # This is a placeholder for a database query.
        # In a real application, this would interact with a database.
        # For now, it will return None, as there's no database connected.
        print(f"Attempting to retrieve museum by name: {name}")
        return None

    @classmethod
    async def get_random_museum(cls):
        # Placeholder for fetching a random museum
        print("Attempting to retrieve a random museum.")
        return None
