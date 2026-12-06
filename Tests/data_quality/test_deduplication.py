"""Comprehensive tests for the content deduplication engine.

Tests cover:
- Title similarity algorithms
- Content hashing
- URL matching
- Quality-based prioritization
- Performance with large datasets
- Edge cases and error handling
- The recency of an item read from the instant its stamp names, with a zone and without (T-409)
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import uuid

import pytest

import src.data_quality.deduplication as deduplication_module
from src.data_quality.deduplication import DeduplicationEngine, _item_id
from src.models.base import TimestampedModel


class SampleContentItem(TimestampedModel):
    """Sample model for content items: a helper, not a test case (T-263)."""

    title: str | None = None
    description: str | None = None
    url: str | None = None
    source: str | None = None
    author: str | None = None
    content: str | None = None
    published_at: datetime | None = None


class SealedContentItem(TimestampedModel):
    """An item that refuses to be turned into text: the engine must key it by its id, never by ``str(item)``."""

    title: str
    description: str = ""
    url: str = ""
    source: str = "sealed"

    def __str__(self) -> str:
        raise AssertionError("the engine turned an item into text to key it (T-240)")


class TestDeduplicationEngine:
    """Test suite for DeduplicationEngine."""

    def test_init_default_parameters(self):
        """Test engine initialization with default parameters."""
        engine = DeduplicationEngine()
        assert engine.title_similarity_threshold == 0.8
        assert len(engine.source_reputation_scores) > 0
        assert "default" in engine.source_reputation_scores

    def test_init_custom_parameters(self):
        """Test engine initialization with custom parameters."""
        engine = DeduplicationEngine(title_similarity_threshold=0.9)
        assert engine.title_similarity_threshold == 0.9

    def test_normalize_text(self):
        """Test text normalization for comparison."""
        engine = DeduplicationEngine()

        # Basic normalization
        assert engine._normalize_text("Hello World") == "hello world"
        assert engine._normalize_text("  Hello   WORLD  ") == "hello world"
        assert engine._normalize_text("Hello, World!") == "hello world"

        # Edge cases
        assert engine._normalize_text("") == ""
        assert engine._normalize_text(None) == ""
        assert engine._normalize_text("   ") == ""

    def test_calculate_title_similarity(self):
        """Test title similarity calculation."""
        engine = DeduplicationEngine()

        # Exact matches
        similarity = engine._calculate_title_similarity("Test Title", "Test Title")
        assert similarity == 1.0

        # Similar titles
        similarity = engine._calculate_title_similarity("Machine Learning Algorithms", "Machine Learning Algorithm Review")
        assert similarity > 0.8

        # Different titles
        similarity = engine._calculate_title_similarity("Machine Learning", "Quantum Physics")
        assert similarity < 0.3

        # Edge cases
        similarity = engine._calculate_title_similarity("", "Test")
        assert similarity == 0.0

        similarity = engine._calculate_title_similarity(None, "Test")
        assert similarity == 0.0

    def test_generate_content_hash(self):
        """Test content hash generation."""
        engine = DeduplicationEngine()

        item1 = SampleContentItem(
            title="Test Title",
            description="Test Description",
            url="https://example.com/test",
        )
        item2 = SampleContentItem(
            title="Test Title",
            description="Test Description",
            url="https://example.com/test",
        )

        hash1 = engine._generate_content_hash(item1)
        hash2 = engine._generate_content_hash(item2)

        # Same content should generate same hash
        assert hash1 == hash2
        assert len(hash1) == 64  # SHA256 hex length

        # Different content should generate different hash
        item3 = SampleContentItem(title="Different Title")
        hash3 = engine._generate_content_hash(item3)
        assert hash1 != hash3

    def test_source_reputation_scoring(self):
        """Test source reputation scoring."""
        engine = DeduplicationEngine()

        # Known sources
        arxiv_item = SampleContentItem(source="arxiv")
        assert engine._get_source_score(arxiv_item) >= 90

        # Unknown source should get default score
        unknown_item = SampleContentItem(source="unknown_source")
        assert engine._get_source_score(unknown_item) == engine.source_reputation_scores["default"]

        # Source from URL
        github_url_item = SampleContentItem(url="https://github.com/user/repo", source=None)
        assert engine._get_source_score(github_url_item) >= 90

    def test_recency_scoring(self):
        """Test recency scoring calculation."""
        engine = DeduplicationEngine()

        # Very recent item
        recent_item = SampleContentItem(created_at=datetime.utcnow())
        recent_score = engine._calculate_recency_score(recent_item)
        assert recent_score >= 0.9

        # Old item (30 days ago)
        old_date = datetime.utcnow() - timedelta(days=30)
        old_item = SampleContentItem(created_at=old_date)
        old_score = engine._calculate_recency_score(old_item)
        assert old_score <= 0.1

        # Very old item should get score 0
        very_old_date = datetime.utcnow() - timedelta(days=100)
        very_old_item = SampleContentItem(created_at=very_old_date)
        very_old_score = engine._calculate_recency_score(very_old_item)
        assert very_old_score == 0.0

    def test_completeness_scoring(self):
        """Test completeness scoring calculation."""
        engine = DeduplicationEngine()

        # Complete item with many fields
        complete_item = SampleContentItem(
            title="Test",
            description="Description",
            url="https://example.com",
            author="Author",
            content="Content",
            source="Source",
        )
        complete_score = engine._calculate_completeness_score(complete_item)
        assert complete_score >= 0.5

        # Minimal item
        minimal_item = SampleContentItem(title="Test")
        minimal_score = engine._calculate_completeness_score(minimal_item)
        assert minimal_score <= 0.2

    def test_quality_scoring(self):
        """Test overall quality scoring."""
        engine = DeduplicationEngine()

        # High-quality item
        high_quality_item = SampleContentItem(
            title="Important Research Paper",
            description="Comprehensive description",
            source="arxiv",
            created_at=datetime.utcnow(),
            url="https://arxiv.org/abs/1234",
            author="Famous Author",
        )
        high_score = engine._calculate_quality_score(high_quality_item)
        assert high_score >= 80.0

        # Low-quality item
        low_quality_item = SampleContentItem(
            title="Brief note",
            created_at=datetime.utcnow() - timedelta(days=60),
            source="unknown_blog",
        )
        low_score = engine._calculate_quality_score(low_quality_item)
        assert low_score <= 60.0

    def test_find_duplicates_by_title(self):
        """Test duplicate detection by title similarity."""
        engine = DeduplicationEngine(title_similarity_threshold=0.8)

        items = [
            SampleContentItem(title="Machine Learning in Healthcare"),
            SampleContentItem(title="Machine Learning for Healthcare"),  # Similar
            SampleContentItem(title="Quantum Computing Basics"),  # Different
            SampleContentItem(title="Machine Learning in Healthcare Review"),  # Similar
        ]

        duplicate_groups = engine._find_duplicates_by_title(items)

        # Should find one duplicate group with 3 similar items
        assert len(duplicate_groups) == 1
        assert len(duplicate_groups[0]) == 3

        # Check that all items in group are indeed similar
        group = duplicate_groups[0]
        for i, item1 in enumerate(group):
            for item2 in group[i + 1 :]:
                similarity = engine._calculate_title_similarity(item1.title, item2.title)
                assert similarity >= 0.8

    def test_find_duplicates_by_content_hash(self):
        """Test duplicate detection by content hash."""
        engine = DeduplicationEngine()

        items = [
            SampleContentItem(
                title="Same Content",
                description="Same description",
                url="https://example.com/same",
            ),
            SampleContentItem(
                title="Same Content",  # Same as above
                description="Same description",
                url="https://example.com/same",  # Same URL for identical content
            ),
            SampleContentItem(title="Different Content", description="Different description"),
        ]

        duplicate_groups = engine._find_duplicates_by_content_hash(items)

        # Should find one duplicate group with 2 items
        assert len(duplicate_groups) == 1
        assert len(duplicate_groups[0]) == 2

    def test_find_duplicates_by_url(self):
        """Test duplicate detection by URL matching."""
        engine = DeduplicationEngine()

        items = [
            SampleContentItem(title="First Article", url="https://example.com/article"),
            SampleContentItem(
                title="Second Article",
                url="https://example.com/article",  # Same URL
            ),
            SampleContentItem(title="Third Article", url="https://example.com/different"),
        ]

        duplicate_groups = engine._find_duplicates_by_url(items)

        # Should find one duplicate group with 2 items
        assert len(duplicate_groups) == 1
        assert len(duplicate_groups[0]) == 2

    def test_select_primary_item(self):
        """Test selection of primary item from duplicate group."""
        engine = DeduplicationEngine()

        # Create items with different quality scores
        high_quality_item = SampleContentItem(
            title="High Quality",
            source="arxiv",
            created_at=datetime.utcnow(),
            description="Detailed description",
        )
        high_quality_item.quality_score = 95.0

        medium_quality_item = SampleContentItem(
            title="Medium Quality",
            source="unknown",
            created_at=datetime.utcnow() - timedelta(days=10),
            description="Brief description",
        )
        medium_quality_item.quality_score = 75.0

        low_quality_item = SampleContentItem(title="Low Quality", created_at=datetime.utcnow() - timedelta(days=60))
        low_quality_item.quality_score = 60.0

        duplicate_group = [low_quality_item, high_quality_item, medium_quality_item]
        primary = engine._select_primary_item(duplicate_group)

        # Should select the highest quality item
        assert primary == high_quality_item

    def test_find_duplicates_comprehensive(self):
        """Test comprehensive duplicate detection with mixed methods."""
        engine = DeduplicationEngine()

        # Create diverse test data
        items = [
            # Title similarity group - very similar titles
            SampleContentItem(title="Machine Learning Review", source="arxiv"),
            SampleContentItem(title="Machine Learning Review Paper", source="github"),
            SampleContentItem(title="Machine Learning Review", source="arxiv"),
            SampleContentItem(title="Machine Learning Review Paper", source="github"),
            SampleContentItem(title="Machine Learning Review Extra", source="techcrunch"),  # Similar enough (>0.8)
            # Content hash group - exact same content
            SampleContentItem(
                title="Research Paper",
                description="Detailed analysis of machine learning algorithms",
                url="https://example.com/research",
            ),
            SampleContentItem(
                title="Research Paper",
                description="Detailed analysis of machine learning algorithms",
                url="https://example.com/research",  # Identical content
            ),
            # URL match group
            SampleContentItem(title="First Article", url="https://example.com/article1"),
            SampleContentItem(title="Second Article", url="https://example.com/article1"),
            # Unique items - clearly different
            SampleContentItem(title="Quantum Computing Fundamentals"),
            SampleContentItem(title="Climate Change Analysis"),
        ]

        result = engine.find_duplicates(items)

        # Should find 3 duplicate groups at minimum (may find more due to title similarity)
        assert len(result.duplicate_groups) >= 3

        # Should have fewer unique items than total items
        assert len(result.unique_items) < len(items)
        assert result.duplicates_removed > 0
        assert result.total_items == len(items)

        # Check that all groups have primary items
        for group in result.duplicate_groups:
            assert group.primary_item is not None
            assert len(group.duplicate_items) >= 1
            assert len(group.items) == len(group.duplicate_items) + 1

    def test_merge_duplicate_groups(self):
        """Test merging of overlapping duplicate groups."""
        engine = DeduplicationEngine()

        item1 = SampleContentItem(title="Test A")
        item2 = SampleContentItem(title="Test A")  # Exact match to A
        item3 = SampleContentItem(title="Test A")  # Exact match to A

        # Create groups that should merge: [item1, item2] and [item2, item3]
        groups = [[item1, item2], [item2, item3]]

        merged = engine._merge_duplicate_groups(groups)

        # Should merge into single group
        assert len(merged) == 1
        assert len(merged[0]) == 3

        # Check that all items are in the merged group (by ID comparison)
        merged_ids = {getattr(item, "id", str(item)) for item in merged[0]}
        expected_ids = {getattr(item, "id", str(item)) for item in [item1, item2, item3]}
        assert merged_ids == expected_ids

    def test_empty_data_handling(self):
        """Test handling of empty data."""
        engine = DeduplicationEngine()

        result = engine.find_duplicates([])
        assert result.total_items == 0
        assert len(result.unique_items) == 0
        assert len(result.duplicate_groups) == 0
        assert result.duplicates_removed == 0

        unique_items = engine.deduplicate_content([])
        assert len(unique_items) == 0

    def test_single_item_handling(self):
        """Test handling of single item."""
        engine = DeduplicationEngine()

        items = [SampleContentItem(title="Single Item")]
        result = engine.find_duplicates(items)

        assert result.total_items == 1
        assert len(result.unique_items) == 1
        assert len(result.duplicate_groups) == 0
        assert result.duplicates_removed == 0

        # Item should not be marked as duplicate
        unique_item = result.unique_items[0]
        assert unique_item.get("is_duplicate") is False
        assert unique_item.get("duplicate_group_id") is None

    def test_performance_large_dataset(self):
        """Test performance with large dataset."""
        import time

        engine = DeduplicationEngine()

        # 2,750 items with some duplicates. Until T-240 the cost grew close to quadratically (measured on
        # 2026-12-01: 1.1 s for 1,375 items, 12.7 s for 5,500, 39.9 s for 11,000): the engine turned every
        # item into text on each lookup of its id, and asked a million times for 5,500 items. It is linear now
        # (4.3 s for 11,000 on the same machine), and the size stays at a quarter of the former 11,000 so the
        # guard against algorithmic blowups costs a second out of every suite run (T-235).
        items = []

        for i in range(2000):
            # Use UUIDs prefix to ensure titles are distinct and sorted distributively
            items.append(SampleContentItem(title=f"{uuid.uuid4()} Unique Item"))

        # Add duplicate groups - use exact matches for better control
        for i in range(250):
            base_title = f"Duplicate Group {uuid.uuid4()}"
            items.extend(
                [
                    SampleContentItem(title=base_title),
                    SampleContentItem(title=base_title),
                    SampleContentItem(title=base_title),
                ]
            )

        # A generous bound: on a loaded machine the run of 2,750 items takes a few seconds.
        start_time = time.time()
        result = engine.find_duplicates(items)
        end_time = time.time()

        processing_time = end_time - start_time
        assert processing_time < 30.0, f"Processing took too long: {processing_time:.2f}s"

        # Should find duplicates (number may vary due to exact matching vs similarity)
        assert len(result.duplicate_groups) >= 250  # At least 250 groups
        assert result.duplicates_removed >= 500  # At least 500 duplicates
        assert len(result.unique_items) <= 2250  # No more than 2250 unique items (2000 + 250 originals)

    def test_an_item_is_keyed_by_its_id_never_by_its_text(self):
        """T-240: ``getattr(item, "id", str(item))`` turned the item into text on every lookup, id or not."""
        engine = DeduplicationEngine()
        items = [SealedContentItem(title=f"Unique {uuid.uuid4()} item") for _ in range(300)]
        for _ in range(100):
            base = f"Group {uuid.uuid4()}"
            items += [SealedContentItem(title=base) for _ in range(3)]
        items += [SealedContentItem(title=f"Paper {base}", description="same body") for base in (str(uuid.uuid4()) for _ in range(20)) for _ in range(2)]
        items += [SealedContentItem(title=f"Link {n}", url="https://example.com/a") for n in range(10)]

        result = engine.find_duplicates(items)  # the items raise if any of them is turned into text

        # 100 groups by title, 20 by title and content, 1 by URL (its titles are near enough to be one group too)
        assert len(result.duplicate_groups) == 121
        assert len(result.unique_items) == len(items) - 2 * 100 - 20 - 9

    def test_an_item_without_an_id_is_its_own_key(self):
        """``_item_id`` keeps what ``getattr(item, "id", str(item))`` meant, building the text only when it is used."""

        class Keyless:
            def __str__(self) -> str:
                return "the item as text"

        class Keyed:
            id = "abc"

            def __str__(self) -> str:
                raise AssertionError("an item with an id is not turned into text")

        assert _item_id(Keyless()) == "the item as text"
        assert _item_id(Keyed()) == "abc"

    def test_statistics_tracking(self):
        """Test that deduplication statistics are properly tracked."""
        engine = DeduplicationEngine()

        items = [
            SampleContentItem(title="Similar Title 1"),
            SampleContentItem(title="Similar Title 2"),
            SampleContentItem(title="Same Content", description="Same"),
            SampleContentItem(title="Same Content", description="Same"),
            SampleContentItem(title="Same Content", description="Same"),  # Same title for hash match
            SampleContentItem(title="URL Test", url="https://example.com"),
            SampleContentItem(title="URL Test 2", url="https://example.com"),
        ]

        result = engine.find_duplicates(items)

        # Check detection stats
        stats = result.detection_stats
        assert stats["title_similarity_matches"] > 0
        assert stats["content_hash_matches"] > 0
        assert stats["url_matches"] > 0
        assert stats["total_comparisons"] > 0

    def test_error_handling(self):
        """Test error handling with invalid data."""
        engine = DeduplicationEngine()

        # Test with malformed items (should not crash)
        items = [
            SampleContentItem(),  # Empty item
            SampleContentItem(title=""),  # Empty title
            SampleContentItem(title="Normal Item"),  # Normal item
        ]

        # Should not raise exceptions
        result = engine.find_duplicates(items)
        # Empty items should be deduplicated against each other
        assert result.total_items == 3
        # Should have 2 unique items: 1 empty group representative + 1 normal item
        assert len(result.unique_items) == 2

    def test_duplicate_group_creation(self):
        """Test duplicate group object creation."""
        engine = DeduplicationEngine()

        items = [
            SampleContentItem(title="Item 1"),
            SampleContentItem(title="Item 2"),
        ]

        # Give items quality scores
        items[0].quality_score = 80.0
        items[1].quality_score = 90.0

        group = engine._create_duplicate_group("test_group", items, "title_similarity")

        assert group.group_id == "test_group"
        assert len(group.items) == 2
        assert len(group.duplicate_items) == 1
        assert group.detection_method == "title_similarity"

        # Check that items were marked correctly (by ID comparison since they're converted to dicts)
        primary_item_id = group.primary_item.get("id")
        duplicate_item_id = group.duplicate_items[0].get("id")

        assert primary_item_id == items[1].id  # Higher quality item should be primary
        assert duplicate_item_id == items[0].id
        assert items[1].is_duplicate is False
        assert items[0].is_duplicate is True
        assert items[1].duplicate_group_id == "test_group"
        assert items[0].duplicate_group_id == "test_group"

    def test_quality_score_calculation_edge_cases(self):
        """Test quality score calculation with edge cases."""
        engine = DeduplicationEngine()

        # Item with minimal fields
        minimal_item = SampleContentItem(title="Minimal")
        score = engine._calculate_quality_score(minimal_item)
        assert 0.0 <= score <= 100.0

        # Item with all fields
        complete_item = SampleContentItem(
            title="Complete",
            description="Description",
            url="https://example.com",
            author="Author",
            content="Content",
            source="arxiv",
        )
        score = engine._calculate_quality_score(complete_item)
        assert 0.0 <= score <= 100.0
        assert score >= engine._get_source_score(complete_item) * 0.4  # Base source score contribution

    # --- The stamp of an item: the same instant, said six ways (T-409) ------------------------------------------------
    # From now on a file mixes the stamps a run wrote without their zone with those a later run wrote with it. The
    # engine reads created_at as the instant it names whichever way it is said, in the clock of Madrid too: its zone
    # used to be dropped where it stood, which kept the wall clock of a moment given in another zone.
    NOON_UTC = [
        "2026-12-06T12:00:00",
        "2026-12-06T12:00:00+00:00",
        "2026-12-06T12:00:00Z",
        "2026-12-06T13:00:00+01:00",
        datetime(2026, 12, 6, 12, 0),
        datetime(2026, 12, 6, 13, 0, tzinfo=timezone(timedelta(hours=1))),
    ]
    NOON_IDS = ["a text without a zone", "a text with +00:00", "a text with Z", "a text in the clock of Madrid", "a naive datetime", "an aware datetime"]
    SIX_HOURS_OLD = 1 - (6 / 24) / 30

    @pytest.mark.parametrize("created_at", NOON_UTC[4:], ids=NOON_IDS[4:])
    def test_an_item_dated_by_a_stamp_with_a_zone_deduplicates_as_one_without_it(self, monkeypatch, created_at) -> None:
        """Through the engine as BaseETL calls it: the six ways of saying one instant, in one list, score alike."""
        monkeypatch.setattr(deduplication_module, "utc_now", lambda: datetime(2026, 12, 6, 18, 0))

        engine = DeduplicationEngine()
        words = ["Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot"]  # titles no two of which are alike: no duplicates
        items = [SampleContentItem(title=word, url=f"https://example.invalid/{index}", created_at=stamp) for index, (word, stamp) in enumerate(zip(words, self.NOON_UTC))]
        result = engine.find_duplicates(items)

        assert result.total_items == len(self.NOON_UTC) == len(result.unique_items)
        expected = round(engine._calculate_quality_score(SampleContentItem(title=words[0], url="https://example.invalid/0", created_at=created_at)), 10)
        assert {round(item["quality_score"], 10) for item in result.unique_items} == {expected}

    @pytest.mark.parametrize(("created_at", "name"), list(zip(NOON_UTC, NOON_IDS)))
    def test_the_recency_of_an_item_is_the_instant_whichever_way_its_stamp_says_it(self, monkeypatch, created_at, name) -> None:
        """Six hours old at six in the afternoon UTC: the item as an ETL hands it when it is not a model."""
        monkeypatch.setattr(deduplication_module, "utc_now", lambda: datetime(2026, 12, 6, 18, 0))

        score = DeduplicationEngine()._calculate_recency_score(SimpleNamespace(created_at=created_at))

        assert score == pytest.approx(self.SIX_HOURS_OLD), name


if __name__ == "__main__":
    pytest.main([__file__])
