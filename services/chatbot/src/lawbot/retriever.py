"""Article index and cosine search (numpy). Vectors come from the model server's embedding model (api_client.Embedder).

Encoding calls are the same as before the move to the model server: the law and decree document lists are
each encoded in one call, and questions use the query prompt.
"""
# pyright: reportAttributeAccessIssue=false, reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# the pyright line above: pandas stubs wrongly infer filter results as ndarray; other checks in this file still apply

import hashlib
from io import BytesIO
from pathlib import Path
from typing import cast

import numpy as np
import pandas as pd

from lawbot.decree import LAW_KIND
from lawbot.hits import Hit
from lawbot_common.definition_links import Article, DefinitionLinks


def doc_text(law):
    """Search document string '근로기준법 제26조(해고의 예고)\\n본문' (article DataFrame -> Series).

    Must match the embedding training text character for character.
    """
    return law['law'] + ' ' + law['article_id'] + '(' + law['title'] + ')\n' + law['text']


class Retriever:
    """Law retrieval (search, rank_all) plus, when enabled, decree retrieval (search_decrees).

    Article arrays (ids, titles, docs, laws, kinds, parent_laws) hold laws first and decrees after
    (the first n_law are laws). CSVs without a kind column (415 and 130 articles) are all laws.
    Law documents are encoded separately, with the same document list, call and max_seq_length as a web app
    with decrees off (encoding all 812 together changes batching and padding after length sorting, which
    can change fp16 values).
    ``decree_max_seq``: max tokens for decree encoding (deploy.DECREE_MAX_SEQ); None skips decree rows.
    ``encoder``: encode(texts, input_type, max_seq_length) -> float32 array (api_client.Embedder; fakes in tests).
    """

    def __init__(self, encoder, law_csv, max_seq_length, decree_max_seq=None, cache=None):
        raw = law_csv if isinstance(law_csv, bytes) else Path(law_csv).read_bytes()
        self.articles_sha256 = hashlib.sha256(raw).hexdigest()
        law = pd.read_csv(BytesIO(raw), encoding='utf-8-sig')
        law = law[law['deleted'] == 0].reset_index(drop=True)  # 415 articles (+ 397 decree articles)
        if 'article_no' in law:  # when article_id contains the law name ('근로기준법 제26조'), keep only the number
            law['article_id'] = law['article_no']
        kind = law['kind'] if 'kind' in law else pd.Series(LAW_KIND, index=law.index)
        dec = law[kind != LAW_KIND].reset_index(drop=True) if decree_max_seq else law.iloc[:0]
        law = law[kind == LAW_KIND].reset_index(drop=True)
        if decree_max_seq and not len(dec):
            source = 'DB 코퍼스' if isinstance(law_csv, bytes) else law_csv
            raise ValueError(f'하위법령(kind 시행령·시행규칙) 조문이 없습니다: {source}')
        both = pd.concat([law, dec], ignore_index=True)
        self.n_law = len(law)
        self.definition_links = DefinitionLinks(
            Article(*row) for row in law[['law', 'article_id', 'title', 'text']].itertuples(index=False, name=None)
        )
        self.ids = both['article_id'].to_numpy()
        self.titles = both['title'].to_numpy()
        self.laws = both['law'].to_numpy()  # article numbers overlap across laws
        self.kinds = (both['kind'] if 'kind' in both else pd.Series(LAW_KIND, index=both.index)).to_numpy()
        self.parent_laws = (
            both['parent_law'] if 'parent_law' in both else both.get('law', pd.Series(None, index=both.index))
        ).to_numpy()
        law_docs = doc_text(law).tolist()
        dec_docs = doc_text(dec).tolist() if len(dec) else []
        self.docs = law_docs + dec_docs
        self.starter = set(law.loc[law['starter'] == 1, 'article_id']) if 'starter' in law else set()
        self.encoder, self.max_seq_length = encoder, max_seq_length
        self.D = self._encode_docs(law_docs, max_seq_length, cache)
        self.D_dec = self._encode_docs(dec_docs, decree_max_seq, cache) if dec_docs else None

    def _encode_docs(self, docs, max_seq, cache):
        """One article document list = one server encode call. Uses ``cache`` (embed_cache.EmbedCache) when it matches."""
        if cache is not None:
            return cache.encode(self.encoder, docs, max_seq)
        return np.asarray(self.encoder.encode(docs, 'document', max_seq), dtype=np.float32)

    def _encode_queries(self, queries):
        """One question list = one server encode call (batch 16, query prompt, same max_seq as laws)."""
        return np.asarray(self.encoder.encode(list(queries), 'query', self.max_seq_length), dtype=np.float32)

    def rank_all(self, queries):
        """Rank law articles (indices 0..n_law-1 are the front of ids)."""
        return np.argsort(-(self._encode_queries(queries) @ self.D.T), axis=1)

    def _hit(self, i, score) -> Hit:
        return Hit(article_id=self.ids[i], title=self.titles[i], doc=self.docs[i], score=score, law=self.laws[i])

    def search(self, query, k=3) -> list[Hit]:
        """Top k law articles (unchanged with decrees on)."""
        vector = self._encode_queries([query])[0]
        s = self.D @ vector
        return [self._hit(i, float(s[i])) for i in np.argsort(-s)[:k]]

    def search_decrees(self, query, k=10) -> list[Hit]:
        """Top k decree articles: the law hit format plus kind ('시행령', '시행규칙') and parent_law ('근로기준법')."""
        if self.D_dec is None:
            raise ValueError('하위법령 검색 인덱스가 없습니다 (LAWBOT_DECREE_ENABLED=1로 시작해야 함)')
        s = self.D_dec @ self._encode_queries([query])[0]
        return [
            cast(
                Hit,
                self._hit(self.n_law + i, float(s[i]))
                | {'kind': self.kinds[self.n_law + i], 'parent_law': self.parent_laws[self.n_law + i]},
            )
            for i in np.argsort(-s)[:k]
        ]
