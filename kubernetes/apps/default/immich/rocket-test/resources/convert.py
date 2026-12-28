"""Experimental, batch-one rewrite of the Immich v2 SigLIP vision graph for ort-rocket's graph matcher."""

import sys
from pathlib import Path

import numpy as np
import onnx
from onnx import external_data_helper as ext
from onnx import helper as h
from onnx import numpy_helper as nh


def rewrite(folder):
    m = onnx.load(folder / "orig.onnx", load_external_data=False)
    g = m.graph
    weights = {x.name: x for x in g.initializer}
    position = weights["visual.trunk.pos_embed"]
    one, tokens, width = position.dims
    assert one == 1
    del position.dims[0]
    hdim = 64
    heads = width // hdim
    assert heads * hdim == width
    layers = sum(x.op_type == "Attention" for x in g.node) - 1
    assert (tokens, width, layers) in [(196, 768, 12), (256, 1024, 24)]
    size = int(tokens**0.5) * 16
    assert [n.op_type for n in g.node[:3]] == ["Cast", "Transpose", "Conv"]
    assert g.node[2].input[0] == "image_chw"
    g.node[2].attribute.append(h.make_attribute("kernel_shape", [16, 16]))
    g.input[0].CopyFrom(
        h.make_tensor_value_info("image", onnx.TensorProto.FLOAT, [1, 3, size, size])
    )
    del g.value_info[:]
    nodes, initializers = [], []

    def const(name, values, dtype=np.int64):
        initializers.append(nh.from_array(np.asarray(values, dtype=dtype), name))
        return name

    shape = const("heads4", [1, tokens, heads, hdim])
    linear = const("back3", [1, tokens, width])
    scale = const("attn_scale", hdim**-0.5, np.float32)

    def separate(tensor, index, name, stream):
        params = {entry.key: entry.value for entry in tensor.external_data}
        assert params["location"] == "model.safetensors"
        assert (
            tensor.data_type == onnx.TensorProto.FLOAT and tensor.dims[-1] == width * 3
        )
        original = np.memmap(
            folder / params["location"],
            np.float32,
            mode="r",
            offset=int(params["offset"]),
            shape=tuple(tensor.dims),
        )
        part = np.ascontiguousarray(original[..., index * width : (index + 1) * width])
        off = stream.tell()
        part.tofile(stream)
        t = nh.from_array(part, name)
        ext.set_external_data(t, "qkv.bin", offset=off, length=part.nbytes)
        t.ClearField("raw_data")
        initializers.append(t)
        return name

    with (folder / "qkv.bin").open("wb") as stream:
        block = 0
        for n in list(g.node)[2:]:
            for j, x in enumerate(n.input):
                if x in ("image_chw", "image_f32"):
                    n.input[j] = "image"
            if n.op_type != "Attention" or block == layers:
                nodes.append(n)
                continue
            mm, add, split = nodes[-3:]
            del nodes[-3:]
            assert [x.op_type for x in (mm, add, split)] == ["MatMul", "Add", "Split"]
            assert list(split.output) == list(n.input)
            attrs = {a.name: h.get_attribute_value(a) for a in n.attribute}
            assert (
                attrs["q_num_heads"] == attrs["kv_num_heads"] == heads
                and not attrs["is_causal"]
            )

            def op(kind, inputs, out, block=block, **kw):
                name = f"b{block}_{out}"
                nodes.append(h.make_node(kind, inputs, [name], name=name, **kw))
                return name

            projections = []
            for i, role in enumerate("qkv"):
                w = separate(weights[mm.input[1]], i, f"w{block}_{role}", stream)
                b = separate(weights[add.input[1]], i, f"b{block}_{role}_bias", stream)
                proj = op("MatMul", [mm.input[0], w], role + "mm")
                proj = op("Add", [proj, b], role + "proj")
                proj = op("Reshape", [proj, shape], role + "4d")
                perm = [0, 2, 3, 1] if i == 1 else [0, 2, 1, 3]
                projections.append(op("Transpose", [proj], role, perm=perm))
            q, k, v = projections
            q = op("Mul", [q, scale], "scaled")
            scores = op("MatMul", [q, k], "scores")
            attn = op("Softmax", [scores], "probs", axis=-1)
            ctx = op("MatMul", [attn, v], "ctx")
            result = op("Transpose", [ctx], "back", perm=[0, 2, 1, 3])
            nodes.append(
                h.make_node("Reshape", [result, linear], list(n.output), name=n.name)
            )
            block += 1
        assert block == layers
    used = {x for n in nodes for x in n.input}
    del g.node[:]
    g.node.extend(nodes)
    del g.initializer[:]
    g.initializer.extend(
        [i for i in [*weights.values(), *initializers] if i.name in used]
    )
    onnx.save(m, folder / "adapted.onnx")
    onnx.checker.check_model(str(folder / "adapted.onnx"))
    print(folder, block, "blocks rewritten", flush=True)


if __name__ == "__main__":
    for folder in sys.argv[1:]:
        rewrite(Path(folder))
