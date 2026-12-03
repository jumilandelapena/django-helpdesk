import math
from unittest import mock

from django.test import SimpleTestCase

from helpdesk.ai import embeddings
from helpdesk.ai.embeddings import HashingEmbedder, cosine_top_k


class HashingEmbedderTests(SimpleTestCase):
    def setUp(self):
        self.embedder = HashingEmbedder(dimensions=256)

    def test_vectors_are_unit_length_and_deterministic(self):
        a = self.embedder.embed("The VPN is down again")
        b = self.embedder.embed("The VPN is down again")
        self.assertEqual(len(a), 256)
        self.assertAlmostEqual(math.sqrt(sum(x * x for x in a)), 1.0, places=6)
        self.assertEqual(a, b)

    def test_empty_text_is_zero_vector(self):
        self.assertEqual(sum(abs(x) for x in self.embedder.embed("")), 0)

    def test_similar_texts_score_higher(self):
        query = self.embedder.embed("Cannot connect to the VPN from home")
        near = self.embedder.embed("VPN connection fails when working from home")
        far = self.embedder.embed("Please send me last month's invoice")
        self.assertGreater(
            embeddings.cosine(query, near), embeddings.cosine(query, far)
        )

    def test_stopwords_are_dropped(self):
        self.assertEqual(self.embedder.tokens("the and of"), [])
        self.assertEqual(self.embedder.tokens("vpn down"), ["vpn", "down", "vpn down"])


class CosineTopKTests(SimpleTestCase):
    def rows(self):
        e = HashingEmbedder(dimensions=128)
        return e, [
            (1, e.embed("printer out of toner")),
            (2, e.embed("vpn down cannot connect")),
            (3, e.embed("vpn keeps disconnecting")),
        ]

    def test_ranks_and_filters(self):
        e, rows = self.rows()
        hits = cosine_top_k(e.embed("vpn down"), rows, k=2, threshold=0.1)
        self.assertEqual([pk for pk, _ in hits], [2, 3])
        self.assertTrue(all(score >= 0.1 for _, score in hits))

    def test_pure_python_matches_numpy(self):
        e, rows = self.rows()
        query = e.embed("vpn down")
        with_np = cosine_top_k(query, rows, k=3)
        with mock.patch.object(embeddings, "np", None):
            without_np = cosine_top_k(query, rows, k=3)
        self.assertEqual([pk for pk, _ in with_np], [pk for pk, _ in without_np])
        for (_, a), (_, b) in zip(with_np, without_np):
            self.assertAlmostEqual(a, b, places=9)

    def test_empty(self):
        self.assertEqual(cosine_top_k([0.0], [], k=3), [])
