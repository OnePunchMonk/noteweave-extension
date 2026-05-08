"""
Venue alias map.

Semantic Scholar's `venue` field uses the canonical (often long) name of
each conference/journal. Users typing into search_papers usually use the
acronym ("NeurIPS", "ICML"). Without aliasing, ES match_phrase("NeurIPS")
finds 294 papers when there are actually 15k+ in the index — they're
indexed under "Neural Information Processing Systems".

Each entry maps the short acronym (case-insensitive) → list of phrases
that should ALL be tried via match_phrase OR. The original user input is
also always tried, so passing the long form works too.

Coverage: top ~25 venues by paper count in the local arxiv_papers index.
Adding a new venue is just appending an entry below — no code change.
"""
from __future__ import annotations


# Map short / common name → list of phrases ES should try via match_phrase OR.
# Lookup is case-insensitive; entries are stored lowercase and matched
# against the user's input lowercased + stripped.
_ALIASES: dict[str, list[str]] = {
    "neurips": [
        "Neural Information Processing Systems",
        "NIPS",
    ],
    "nips": [
        "Neural Information Processing Systems",
        "NeurIPS",
    ],
    "icml": [
        "International Conference on Machine Learning",
    ],
    "iclr": [
        "International Conference on Learning Representations",
    ],
    "cvpr": [
        "Computer Vision and Pattern Recognition",
        "IEEE/CVF Conference on Computer Vision and Pattern Recognition",
    ],
    "iccv": [
        "IEEE International Conference on Computer Vision",
        "IEEE/CVF International Conference on Computer Vision",
    ],
    "eccv": [
        "European Conference on Computer Vision",
    ],
    "acl": [
        "Annual Meeting of the Association for Computational Linguistics",
        "Association for Computational Linguistics",
    ],
    "emnlp": [
        "Conference on Empirical Methods in Natural Language Processing",
        "Empirical Methods in Natural Language Processing",
    ],
    "naacl": [
        "North American Chapter of the Association for Computational Linguistics",
    ],
    "ijcai": [
        "International Joint Conference on Artificial Intelligence",
    ],
    "kdd": [
        "Knowledge Discovery and Data Mining",
        "ACM SIGKDD",
    ],
    "icassp": [
        "IEEE International Conference on Acoustics, Speech, and Signal Processing",
        "IEEE International Conference on Acoustics, Speech and Signal Processing",
    ],
    "icra": [
        "IEEE International Conference on Robotics and Automation",
    ],
    "iros": [
        "IEEE/RJS International Conference on Intelligent RObots and Systems",
        "IEEE/RSJ International Conference on Intelligent Robots and Systems",
    ],
    "aistats": [
        "International Conference on Artificial Intelligence and Statistics",
    ],
    "miccai": [
        "International Conference on Medical Image Computing and Computer-Assisted Intervention",
        "Medical Image Computing and Computer-Assisted Intervention",
    ],
    "wacv": [
        "IEEE Workshop/Winter Conference on Applications of Computer Vision",
        "IEEE Winter Conference on Applications of Computer Vision",
    ],
    "mm": [
        "ACM Multimedia",
        "ACM International Conference on Multimedia",
    ],
    "acmmm": [
        "ACM Multimedia",
        "ACM International Conference on Multimedia",
    ],
    "www": [
        "The Web Conference",
        "International World Wide Web Conference",
    ],
    "cikm": [
        "International Conference on Information and Knowledge Management",
    ],
    "isit": [
        "International Symposium on Information Theory",
    ],
    "tmlr": [
        "Trans. Mach. Learn. Res.",
        "Transactions on Machine Learning Research",
    ],
    "jmlr": [
        "Journal of machine learning research",
        "Journal of Machine Learning Research",
    ],
    "pnas": [
        "Proceedings of the National Academy of Sciences",
    ],
    "uai": [
        "Conference on Uncertainty in Artificial Intelligence",
    ],
    "cdc": [
        "IEEE Conference on Decision and Control",
    ],
    "colt": [
        "Conference on Learning Theory",
        "Annual Conference on Learning Theory",
    ],
    "sigir": [
        "Annual International ACM SIGIR Conference on Research and Development in Information Retrieval",
        "International ACM SIGIR Conference on Research and Development in Information Retrieval",
        "ACM SIGIR Conference",
    ],
    "siggraph": [
        "ACM SIGGRAPH",
        "ACM Transactions on Graphics",
    ],
    "stoc": [
        "Symposium on the Theory of Computing",
        "ACM Symposium on Theory of Computing",
    ],
    "focs": [
        "Foundations of Computer Science",
        "IEEE Symposium on Foundations of Computer Science",
    ],
    "soda": [
        "ACM-SIAM Symposium on Discrete Algorithms",
        "Symposium on Discrete Algorithms",
    ],
    "chi": [
        "International Conference on Human Factors in Computing Systems",
        "ACM Conference on Human Factors in Computing Systems",
    ],
    "uist": [
        "ACM Symposium on User Interface Software and Technology",
        "User Interface Software and Technology",
    ],
    "osdi": [
        "USENIX Symposium on Operating Systems Design and Implementation",
        "Operating Systems Design and Implementation",
    ],
    "sosp": [
        "ACM Symposium on Operating Systems Principles",
        "Symposium on Operating Systems Principles",
    ],
    "nsdi": [
        "USENIX Symposium on Networked Systems Design and Implementation",
    ],
    "sigcomm": [
        "ACM SIGCOMM",
        "Conference on Applications, Technologies, Architectures, and Protocols for Computer Communications",
    ],
    "infocom": [
        "IEEE Conference on Computer Communications",
    ],
}


def expand_venue(user_input: str) -> list[str]:
    """Return every venue phrase to try for `user_input`, deduped.

    The user's input is always first (preserves their casing). If we have
    aliases for the lowercased/stripped form, those are appended.
    For long-form input (e.g. user pastes "Neural Information Processing
    Systems") we just return that one phrase since there's no useful
    expansion.
    """
    raw = (user_input or "").strip()
    if not raw:
        return []
    key = raw.lower()
    out = [raw]
    aliases = _ALIASES.get(key)
    if aliases:
        for a in aliases:
            if a not in out:
                out.append(a)
    return out
