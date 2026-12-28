"""크로마키 분리 추론(BiRefNet_lite MIT / RMBG-1.4 비교용) — godsunbi chromakey/hark run_birefnet.py 와 같은 전처리.
usage: python3 ck_infer.py <model birefnet|rmbg> <src.mp4> <chunk> <out.u8> [maxf]
60프레임 청크 하나를 추론해 프레임당 1280x720 uint8 alpha 를 이어 붙여 쓴다."""
import sys, time, subprocess, numpy as np, cv2, onnxruntime as ort
W, H, CH = 1280, 720, 60
MEAN = np.array([0.485, 0.456, 0.406], np.float32); STD = np.array([0.229, 0.224, 0.225], np.float32)
kind, src, ci, out = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
maxf = int(sys.argv[5]) if len(sys.argv) > 5 else 10**9
p = subprocess.run(["ffmpeg", "-v", "error", "-i", src, "-vf", f"select=between(n\\,{ci*CH}\\,{min(maxf,(ci+1)*CH)-1})",
                    "-vsync", "0", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"], stdout=subprocess.PIPE, check=True).stdout
fr = np.frombuffer(p, np.uint8).reshape(-1, H, W, 3)
so = ort.SessionOptions(); so.intra_op_num_threads = 4; so.log_severity_level = 3
so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
sess = ort.InferenceSession(f"model_{kind}.onnx", so, providers=["CPUExecutionProvider"])
inp = sess.get_inputs()[0].name
t0 = time.time()
with open(out, "wb") as fo:
    for i, f in enumerate(fr):
        rgb = cv2.cvtColor(f, cv2.COLOR_BGR2RGB)
        x = cv2.resize(rgb, (1024, 1024), interpolation=cv2.INTER_LINEAR).astype(np.float32) / 255.0
        if kind == "birefnet":
            x = ((x - MEAN) / STD).transpose(2, 0, 1)[None].astype(np.float32)
            lg = sess.run(None, {inp: x})[0][0, 0]
            a = 1.0 / (1.0 + np.exp(-lg))
        else:   # pickle/run_rmbg.py 와 같은 전처리
            x = (x - 0.5).transpose(2, 0, 1)[None].astype(np.float32)
            pr = sess.run(None, {inp: x})[0][0, 0]
            a = (pr - pr.min()) / (pr.max() - pr.min() + 1e-8)
        a = cv2.resize(a.astype(np.float32), (W, H), interpolation=cv2.INTER_LINEAR)
        fo.write((np.clip(a, 0, 1) * 255.0 + 0.5).astype(np.uint8).tobytes())
        if i % 10 == 0:
            print(f"[{kind} c{ci}] {i}/{len(fr)} {(time.time()-t0)/(i+1):.2f}s/f", flush=True)
print("done", len(fr), f"{(time.time()-t0)/max(1,len(fr)):.2f}s/f")
