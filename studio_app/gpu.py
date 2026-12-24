"""One serial model worker per GPU. SDPA requests may contain a static pair."""

import threading
from concurrent.futures import Future

import neural


def generator(index, engine):
    import torch

    torch.cuda.set_device(index)
    torch.set_num_threads(2)
    if engine == "faster":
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

    neural.initialize(index, attention="sdpa")
    return neural.model.generate_custom_voice


def serve(index, engine, pipe):
    try:
        call = generator(index, engine)
    except Exception as exc:
        neural.log.exception("gpu.init.failed")
        pipe.send((False, str(exc)))
        return
    while True:
        try:
            request = pipe.recv()
        except EOFError:
            return
        if request is None:
            return
        paired, args = request
        try:
            if paired:
                result = neural.synthesize_pair(*args, generate=call)
            else:
                result = neural.synthesize(*args, generate=call)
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
            self.pipe.send((fn is neural.synthesize_pair, args))
            ok, result = self.pipe.recv()
            if not ok:
                raise RuntimeError(result)
            future.set_result(result)
        except Exception as exc:
            future.set_exception(exc)
        return future


class Card:
    def __init__(self, index):
        self.index = index
        self.process = self.engine = None
        self.free = []
        self.used = 0

    def start(self, engine):
        neural.check_weights()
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
        self.engine = engine
        self.process = ctx.Process(
            target=serve, args=(self.index, engine, child), daemon=True
        )
        self.process.start()
        child.close()


class Devices:
    def __init__(self):
        self.cards = [Card(i) for i in range(2)]
        self.changed = threading.Condition()

    def get(self, engine):
        with self.changed:
            while True:
                for card in sorted(
                    self.cards, key=lambda c: (c.used, c.engine != engine)
                ):
                    if not card.used and (
                        card.engine != engine or not card.process.is_alive()
                    ):
                        card.start(engine)
                    if card.engine == engine and card.free and card.process.is_alive():
                        card.used += 1
                        return card.free.pop()
                self.changed.wait()

    def put(self, lane):
        with self.changed:
            lane.card.used -= 1
            lane.card.free.append(lane)
            self.changed.notify_all()
