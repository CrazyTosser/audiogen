"""One serial model worker per GPU. SDPA requests may contain a static pair."""

import threading
from concurrent.futures import Future

import neural


OPERATIONS = {
    "single": ("custom", neural.synthesize),
    "pair": ("custom", neural.synthesize_pair),
    "design": ("design", neural.synthesize_design),
    "clone": ("base", neural.synthesize_clone),
}


def generator(index, engine, kind):
    import torch

    torch.cuda.set_device(index)
    torch.set_num_threads(2)
    if engine == "faster" and kind == "custom":
        from faster_qwen3_tts import FasterQwen3TTS

        neural.gpu_index = index
        fast = FasterQwen3TTS.from_pretrained(
            str(neural.WEIGHTS),
            device=f"cuda:{index}",
            dtype=torch.bfloat16,
            attn_implementation="sdpa",
            local_files_only=True,
        )

        def generate(**options):
            return fast.generate_custom_voice(
                **{k: v for k, v in options.items() if not k.startswith("subtalker_")}
            )

        return generate

    neural.initialize(index, attention="sdpa", kind=kind)
    if kind == "design":
        return neural.model.generate_voice_design
    if kind == "base":
        return neural.model.generate_voice_clone
    return neural.model.generate_custom_voice


def serve(index, engine, kind, pipe):
    try:
        call = generator(index, engine, kind)
    except Exception as exc:
        neural.log.exception("gpu.init.failed")
        pipe.send((None, str(exc)))
        return
    while True:
        try:
            request = pipe.recv()
        except EOFError:
            return
        if request is None:
            return
        operation, args = request
        try:
            required, fn = OPERATIONS[operation]
            if required != kind:
                raise ValueError("Операция несовместима с моделью.")
            result = fn(*args, generate=call)
            pipe.send((True, dict(result, engine=engine)))
        except Exception as exc:
            neural.log.exception("gpu.synthesis.failed")
            pipe.send((False, str(exc) or type(exc).__name__))


class Lane:
    def __init__(self, card, pipe):
        self.card, self.pipe = card, pipe

    def submit(self, fn, *args):
        future = Future()
        try:
            operation = next(k for k, (_, handler) in OPERATIONS.items() if handler is fn)
            self.pipe.send((operation, args))
            ok, result = self.pipe.recv()
            if ok is None:
                self.card.kind = None
            if not ok:
                raise RuntimeError(result)
            future.set_result(result)
        except Exception as exc:
            if isinstance(exc, (EOFError, OSError)):
                self.card.kind = None
                exc = RuntimeError("Потеряно соединение с процессом синтеза.")
            future.set_exception(exc)
        return future


class Card:
    def __init__(self, index):
        self.index = index
        self.process = self.engine = self.kind = None
        self.free = []
        self.used = 0

    def start(self, engine, kind):
        neural.check_weights(kind)
        if self.process:
            for lane in self.free:
                try:
                    lane.pipe.send(None)
                except OSError:
                    pass
                lane.pipe.close()
            self.process.join(5)
            if self.process.is_alive():
                self.process.terminate()
                self.process.join()
        ctx = neural.multiprocessing.get_context("spawn")
        parent, child = ctx.Pipe()
        self.free = [Lane(self, parent)]
        self.engine, self.kind = engine, kind
        self.process = ctx.Process(
            target=serve, args=(self.index, engine, kind, child), daemon=True
        )
        self.process.start()
        child.close()


class Devices:
    def __init__(self):
        self.cards = [Card(i) for i in range(2)]
        self.changed = threading.Condition()

    def get(self, engine, kind="custom"):
        with self.changed:
            while True:
                for card in sorted(
                    self.cards, key=lambda c: (c.used, (c.kind, c.engine) != (kind, engine))
                ):
                    if not card.used and (
                        (card.kind, card.engine) != (kind, engine) or not card.process.is_alive()
                    ):
                        card.start(engine, kind)
                    if card.kind == kind and card.engine == engine and card.free and card.process.is_alive():
                        card.used += 1
                        return card.free.pop()
                self.changed.wait()

    def put(self, lane):
        with self.changed:
            lane.card.used -= 1
            lane.card.free.append(lane)
            self.changed.notify_all()
