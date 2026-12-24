"""Optional offline sentence encoder. Dependencies load only on construction."""
from hashlib import sha256
from pathlib import Path


class MiniLM:
    def __init__(self, folder):
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        model = Path(folder, "model.onnx").read_bytes()
        tokenizer = Path(folder, "tokenizer.json").read_bytes()
        self.name = "mean-text-v2:" + sha256(model + tokenizer).hexdigest()
        self.np = np
        self.tokenizer = Tokenizer.from_str(tokenizer.decode("utf-8"))
        self.tokenizer.enable_padding()
        self.tokenizer.enable_truncation(max_length=256)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        self.session = ort.InferenceSession(model, options, providers=["CPUExecutionProvider"])

    def _token_sums(self, batch):
        np = self.np
        ids = np.asarray([t.ids for t in batch], dtype=np.int64)
        mask = np.asarray([t.attention_mask for t in batch], dtype=np.int64)
        inputs = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
        hidden = self.session.run(None, {i.name: inputs[i.name] for i in self.session.get_inputs()})[0]
        return (hidden * mask[:, :, None]).sum(axis=1)

    def encode(self, texts, *, exchanges=()):
        """Pool all token windows of an exchange into one searchable L3 vector."""
        np = self.np
        batch = self.tokenizer.encode_batch(texts)
        sums = self._token_sums(batch)
        counts = np.array([sum(t.attention_mask) for t in batch])
        # Keep model batches bounded even for a single very long answer.
        for i in exchanges:
            overflow = batch[i].overflowing
            for start in range(0, len(overflow), 32):
                windows = overflow[start:start + 32]
                sums[i] += self._token_sums(windows).sum(axis=0)
                counts[i] += sum(sum(t.attention_mask) for t in windows)
        vectors = sums / counts[:, None]
        vectors /= np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-12)
        return [row.tobytes() for row in vectors.astype("<f4")]

    def similarities(self, query, rows):
        np = self.np
        vector = np.frombuffer(self.encode([query])[0], dtype="<f4")
        while batch := rows.fetchmany(1024):
            matrix = np.frombuffer(b"".join(r[1] for r in batch), dtype="<f4").reshape(len(batch), -1)
            for (ref, _), score in zip(batch, matrix @ vector):
                if score >= 0.45:
                    yield float(score), ref
