from contextlib import closing
import unittest

from device.reader.dialogue.annotations import AnnotationStore, LocationConfirmationRequired, capture_annotation_location
from test_spoken_question import Reader


class AnnotationTests(unittest.TestCase):
    def test_confirm_version_page_and_deduplicate(self):
        reader = Reader()
        reader._manifest["segments"][0]["page"] = 2
        with closing(AnnotationStore(":memory:")) as store:
            args = dict(event_id="a", kind="idea", text="我喜欢纸船")
            with self.assertRaises(LocationConfirmationRequired):
                store.save(reader, **args, confirmation=None)
            location = capture_annotation_location(reader)
            record = store.save(reader, **args, confirmation=location)
            self.assertEqual((record["page"], record["segmentId"], record["packRevision"]), (2, "seg-1", 3))
            self.assertEqual(store.save(reader, **args, confirmation=location), record)
            reader.switch_child()
            with self.assertRaises(LocationConfirmationRequired):
                store.save(reader, **args, confirmation=location)
