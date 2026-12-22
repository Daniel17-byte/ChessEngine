"""Optional inference-only runtimes. Exports are separate from training weights."""
import json
import logging
import os
import platform
import sys
from pathlib import Path

import numpy as np
import torch

from config import paths

BACKENDS = ("auto", "mixed", "torch", "cpu", "fp16", "mps", "mps-fp16", "onnx", "int8", "coreml")


def optional_dependencies():
    deps = paths.ROOT / 'outputs/inference_deps'
    if deps.is_dir() and str(deps) not in sys.path:
        sys.path.append(str(deps))


def directory(path):
    path = Path(path)
    st = path.stat()
    return paths.OUTPUTS / 'inference' / f'{path.stem}-{st.st_size}-{st.st_mtime_ns}'


def signature():
    return [platform.node(), platform.machine(), str(torch.__version__), torch.get_num_threads()]


def recommended(path):
    try:
        report = json.loads((directory(path) / 'benchmark.json').read_text())
        if report['signature'] == signature():
            name = report['recommended']
            if name in BACKENDS and name != 'auto':
                return name
    except (OSError, KeyError, ValueError, TypeError):
        pass
    return 'torch'


class Runtime(torch.nn.Module):
    def __init__(self, backend, path, n_moves):
        super().__init__()
        self.backend = backend
        self.n_moves = n_moves
        optional_dependencies()
        folder = directory(path)
        if backend == 'coreml':
            self.native = None
            if os.getenv('CHESS_RUST_COREML', '1') != '0':
                from search.native_search import rust
                if hasattr(rust, 'CoreML'):
                    try:
                        self.native = rust.CoreML(str(folder/'network.mlpackage'), n_moves)
                        return
                    except RuntimeError as exc:
                        logging.warning('Native CoreML load failed, using coremltools: %s', exc)
            import coremltools as ct
            self.session = ct.models.MLModel(str(folder/'network.mlpackage'), compute_units=ct.ComputeUnit.ALL)
        elif backend in ('onnx', 'int8'):
            import onnxruntime as ort
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = torch.get_num_threads()
            opts.add_session_config_entry('session.intra_op.allow_spinning', '0')
            self.session = ort.InferenceSession(str(folder/f'{backend}.onnx'), opts,
                                               providers=['CPUExecutionProvider'])
        else:
            raise ValueError(backend)

    def forward(self, x):
        arr = x.detach().cpu().float().contiguous().numpy()
        if self.backend == 'coreml':
            if self.native is not None:
                policy, value = self.native.predict(arr)
                return (torch.frombuffer(policy, dtype=torch.float32).view(len(arr), self.n_moves),
                        torch.frombuffer(value, dtype=torch.float32).view(len(arr), 1))
            outputs = [self.session.predict({'board': arr[i:i+128]}) for i in range(0,len(arr),128)]
            result = [np.concatenate([o[name] for o in outputs]) for name in ('policy', 'value')]
        else:
            result = self.session.run(['policy','value'], {'board':arr})
        return tuple(torch.from_numpy(a).float() for a in result)


class Half(torch.nn.Module):
    def __init__(self, model):
        super().__init__()
        self.model = model.half()
        self.n_moves = model.n_moves

    def forward(self, x):
        return tuple(t.float() for t in self.model(x.half()))


def export(model, path, backend):
    optional_dependencies()
    folder = directory(path)
    folder.mkdir(exist_ok=True, parents=True)
    sample = torch.zeros(1,18,8,8)
    if backend == 'onnx':
        torch.onnx.export(model, sample, str(folder/'onnx.onnx'), dynamo=False, opset_version=18,
                          input_names=['board'], output_names=['policy','value'],
                          dynamic_axes={name:{0:'batch'} for name in ('board','policy','value')})
    elif backend == 'int8':
        from onnxruntime.quantization import quantize_dynamic, QuantType
        quantize_dynamic(str(folder/'onnx.onnx'), str(folder/'int8.onnx'),
                         op_types_to_quantize=['MatMul','Gemm'], weight_type=QuantType.QInt8)
    elif backend == 'coreml':
        import coremltools as ct
        traced = torch.jit.trace(model, sample)
        network = ct.convert(traced, convert_to='mlprogram', compute_precision=ct.precision.FLOAT16,
            inputs=[ct.TensorType(name='board', shape=(ct.RangeDim(1,128),18,8,8))],
            outputs=[ct.TensorType(name='policy'), ct.TensorType(name='value')], skip_model_load=True)
        network.save(str(folder/'network.mlpackage'))
    else:
        raise ValueError(backend)


def configure_bot(bot, name, path):
    """Apply a validated backend before any games start, without mutating shared weights."""
    import copy
    from models.inference import shared_model
    automatic = name == 'auto'
    if automatic:
        if os.getenv('CHESS_INFERENCE_DEVICE', 'auto').lower() != 'auto':
            return 'torch'
        name = recommended(path)
        if name.startswith('mps') and not torch.backends.mps.is_available():
            return 'torch'
        if (name == 'mps' and bot.default_strategy == 'mcts'
                and (directory(path)/'network.mlpackage').is_dir()):
            name = 'mixed'
    if name == 'torch':
        return name
    if name == 'mixed' and not torch.backends.mps.is_available():
        logging.warning('MPS unavailable, keeping PyTorch')
        return 'torch'
    device = torch.device('mps' if name.startswith('mps') or name == 'mixed' else 'cpu')
    n = len(bot.idx_to_move)
    if name in ('coreml', 'onnx', 'int8'):
        model = Runtime(name, path, n)
    else:
        model = shared_model(path, n, device)
        if name.endswith('fp16'):
            model = Half(copy.deepcopy(model))
    model.eval()
    with torch.inference_mode():
        policy, value = model(torch.zeros(1,18,8,8,device=device))
        if (policy.shape != (1,n) or value.shape != (1,1) or
                not torch.isfinite(policy).all() or not torch.isfinite(value).all()):
            raise ValueError('Invalid inference output')
    reviewer = None
    if name == 'mixed':
        try:
            candidate = Runtime('coreml', path, n).eval()
            with torch.inference_mode():
                p, v = candidate(torch.zeros(1,18,8,8))
                if (p.shape != policy.shape or v.shape != value.shape or
                        not torch.isfinite(p).all() or not torch.isfinite(v).all()):
                    raise ValueError('Invalid Core ML heads')
            reviewer = candidate
        except Exception as exc:
            logging.warning('Core ML unavailable, using MPS for review: %s', exc)
            name = 'mps'
    bot.mcts.review_model = reviewer
    bot.device = bot.mcts.device = device
    bot.model = bot.mcts.model = model
    bot.mcts.reset_tree()
    bot.mcts.clear_cache()
    bot._recent_predictions.clear()
    return name
