"""Two independent talkers share a per-frame code predictor on each SDPA GPU."""
import copy
import threading
from concurrent.futures import Future
from types import SimpleNamespace

import neural


class FrameBatch:
    """Combine the next codec frame of whichever streams are currently decoding."""
    def __init__(self, predict, concat, wait=.005):
        self._predict = predict
        self.concat = concat
        self.wait = wait
        self.lock = threading.Condition()
        self.pending = []
        self.pairs = 0
        self.active = 0
        self.predict_lock = threading.Lock()

    def predict(self, **kwargs):
        with self.predict_lock:
            return self._predict(**kwargs)

    def __call__(self, *, inputs_embeds, **kwargs):
        ticket = Future()
        with self.lock:
            if self.pending:
                self.pending.append((inputs_embeds, ticket, kwargs))
                self.lock.notify()
                leader = False
            else:
                leader = True
                self.pending.append((inputs_embeds, ticket, kwargs))
                if self.active > 1:
                    self.lock.wait_for(lambda: len(self.pending) == 2, self.wait)
                batch, self.pending = self.pending, []
        if leader:
            try:
                if len(batch) == 2 and batch[0][2] == batch[1][2]:
                    self.pairs += 1
                    if self.pairs == 1 or self.pairs % 100 == 0:
                        neural.log.debug("sdpa.frame_batch size=2 total=%d", self.pairs)
                    data = self.concat([b[0] for b in batch], dim=0)
                    sequences = self.predict(inputs_embeds=data, **kwargs).sequences
                    for i, (_, result, _) in enumerate(batch):
                        result.set_result(SimpleNamespace(sequences=sequences[i:i+1]))
                else:
                    for data, result, options in batch:
                        result.set_result(self.predict(inputs_embeds=data, **options))
            except Exception as exc:
                for _, result, _ in batch:
                    if not result.done():
                        result.set_exception(exc)
        return ticket.result()


def generators(index, engine):
    import torch
    torch.cuda.set_device(index)
    torch.set_num_threads(2)
    if engine == "faster":
        from faster_qwen3_tts import FasterQwen3TTS
        neural.gpu_index = index
        fast = FasterQwen3TTS.from_pretrained(str(neural.WEIGHTS), device=f"cuda:{index}",
            dtype=torch.bfloat16, attn_implementation="sdpa", local_files_only=True)

        def generate(**options):
            return fast.generate_custom_voice(**{k: v for k, v in options.items()
                                                 if not k.startswith("subtalker_")})
        return [generate]

    neural.initialize(index, attention="sdpa")
    base = neural.model
    predictor = base.model.talker.code_predictor
    frames = FrameBatch(predictor.generate, torch.cat)
    predictor.generate = frames

    def slot():
        # Keep rope_deltas and generation state private; weights stay shared.
        wrapper = copy.copy(base)
        wrapper.model = copy.copy(base.model)
        wrapper.model._modules = base.model._modules.copy()
        wrapper.model.talker = copy.copy(base.model.talker)

        def generate(**kwargs):
            with frames.lock:
                frames.active += 1
            try:
                return wrapper.generate_custom_voice(**kwargs)
            finally:
                with frames.lock:
                    frames.active -= 1
                    frames.lock.notify_all()
        return generate
    return [slot(), slot()]


def serve(index, engine, pipes):
    import torch
    try:
        calls = generators(index, engine)
    except Exception as exc:
        neural.log.exception("gpu.init.failed")
        for pipe in pipes:
            pipe.send((False, str(exc)))
        return

    def loop(pipe, call):
        torch.cuda.set_device(index)
        while True:
            try:
                args = pipe.recv()
            except EOFError:
                return
            if args is None:
                return
            try:
                result = neural.synthesize(*args, generate=call)
                pipe.send((True, dict(result, engine=engine)))
            except Exception as exc:
                neural.log.exception("gpu.synthesis.failed")
                pipe.send((False, str(exc) or type(exc).__name__))

    threads = [threading.Thread(target=loop, args=pair) for pair in zip(pipes, calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


class Lane:
    def __init__(self, card, pipe):
        self.card, self.pipe = card, pipe

    def submit(self, fn, *args):
        future = Future()
        try:
            self.pipe.send(args)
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
        pairs = [ctx.Pipe() for _ in range(2 if engine == "sdpa-b2" else 1)]
        self.free = [Lane(self, p) for p, _ in pairs]
        self.engine = engine
        self.process = ctx.Process(target=serve, args=(self.index, engine, [c for _, c in pairs]),
                                   daemon=True)
        self.process.start()
        for _, c in pairs:
            c.close()


class Devices:
    def __init__(self):
        self.cards = [Card(i) for i in range(2)]
        self.changed = threading.Condition()

    def get(self, engine):
        with self.changed:
            while True:
                for card in sorted(self.cards, key=lambda c: (c.used, c.engine != engine)):
                    if not card.used and (card.engine != engine or not card.process.is_alive()):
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
