"""
Contador de Cofres (Fortnite)
Ventana flotante que cuenta los cofres abiertos:
  - por SONIDO: compara el audio del sistema con una muestra grabada del cofre.
  - por PANTALLA: compara una zona de la pantalla con una captura de referencia.
  - a mano: atajos de teclado globales o clic derecho.
Solo LEE audio y pantalla; no toca el juego.
"""
import ctypes
import json
import os
import queue
import subprocess
import threading
import time
import wave
from collections import deque

import tkinter as tk
from tkinter import messagebox, simpledialog

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageTk

BASE = os.path.dirname(os.path.abspath(__file__))


def ruta(*p):
    return os.path.join(BASE, *p)


CONFIG_PATH = ruta("config.json")
ESTADO_PATH = ruta("estado.json")
TXT_PATH = ruta("contador.txt")
REF_SONIDO = ruta("assets", "sonido_ref.npz")
REF_SONIDO_WAV = ruta("assets", "sonido_ref.wav")
REF_ZONA = ruta("assets", "zona_ref.png")

DEFAULT_CONFIG = {
    "diseno": {
        "ancho": 329, "alto": 106, "escala": 1.0,
        "color_fondo": "#D39E37", "color_borde": "#A17A11",
        "grosor_borde": 5, "radio": 10,
        "imagen": "assets/cofre.png",
        "imagen_x": 5, "imagen_y": 13, "imagen_ancho": 123, "imagen_alto": 79,
        "numero_x": 134, "numero_margen_derecho": 8,
        "numero_tamano": 96, "color_numero": "#FFFFFF",
        "fuente": "assets/fuente.otf",
    },
    "deteccion": {
        "modo": "cualquiera",          # "cualquiera" o "ambos"
        "sonido_activo": True,
        "pantalla_activa": True,
        "umbral_sonido": 0.55,
        "umbral_pantalla": 0.8,
        "espera_segundos": 3.0,
        "ventana_ambos_segundos": 2.0,
        "segundos_grabacion": 4.0,
    },
    "atajos": {"sumar": "F8", "restar": "F7", "grabar_sonido": "F9", "capturar_zona": "F10"},
    "ventana": {"x": 60, "y": 60, "siempre_encima": True},
}


def mezclar(base, extra):
    out = dict(base)
    for k, v in (extra or {}).items():
        out[k] = mezclar(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


def leer_json(path, defecto):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return defecto


def escribir_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def zscore_corr(a, b):
    a = a - a.mean()
    b = b - b.mean()
    den = np.sqrt((a * a).sum() * (b * b).sum())
    return float((a * b).sum() / den) if den > 1e-9 else 0.0


# ----------------------------------------------------------------- atajos
VK = {f"F{i}": 0x6F + i for i in range(1, 25)}
VK.update({f"NUM{i}": 0x60 + i for i in range(10)})
VK.update({chr(c): c for c in range(ord("A"), ord("Z") + 1)})
VK.update({str(i): 0x30 + i for i in range(10)})
VK.update({"INSERT": 0x2D, "DELETE": 0x2E, "HOME": 0x24, "END": 0x23, "PAGEUP": 0x21,
           "PAGEDOWN": 0x22, "PAUSE": 0x13, "SCROLLLOCK": 0x91,
           "CTRL": 0x11, "ALT": 0x12, "SHIFT": 0x10})


def parse_atajo(texto):
    try:
        return [VK[p.strip().upper()] for p in str(texto).split("+") if p.strip()]
    except KeyError:
        return None


# ----------------------------------------------------------------- audio
class DetectorSonido(threading.Thread):
    """Captura el audio del sistema (loopback WASAPI) y lo compara con la muestra."""
    HOP_S = 0.02     # 20 ms por cuadro
    BANDAS = 32
    MAX_REF = 60     # 1.2 s máximo de muestra

    def __init__(self, app):
        super().__init__(daemon=True)
        self.app = app
        self.lock = threading.Lock()
        self.score = 0.0
        self.estado = "iniciando…"
        self.ref = None
        self.grabando = None
        self.rate = None
        self.cargar_ref()

    # --- características: energía logarítmica en 32 bandas, cada 20 ms
    def preparar(self, rate):
        self.rate = rate
        self.hop = int(rate * self.HOP_S)
        self.win = self.hop * 2
        self.ventana = np.hanning(self.win).astype(np.float32)
        freqs = np.fft.rfftfreq(self.win, 1.0 / rate)
        bordes = np.geomspace(150, min(12000, rate * 0.45), self.BANDAS + 1)
        M = np.zeros((self.BANDAS, len(freqs)), np.float32)
        for i in range(self.BANDAS):
            sel = (freqs >= bordes[i]) & (freqs < bordes[i + 1])
            if not sel.any():
                sel = np.abs(freqs - np.sqrt(bordes[i] * bordes[i + 1])) == np.abs(
                    freqs - np.sqrt(bordes[i] * bordes[i + 1])).min()
            M[i, sel] = 1.0 / sel.sum()
        self.M = M

    def rasgo(self, buf):
        spec = np.abs(np.fft.rfft(buf * self.ventana)) ** 2
        return np.log10(self.M @ spec + 1e-10), float(np.sqrt(np.mean(buf * buf)))

    def rasgos_offline(self, x):
        buf = np.zeros(self.win, np.float32)
        F, R = [], []
        for i in range(0, len(x) - self.hop + 1, self.hop):
            buf = np.concatenate([buf[self.hop:], x[i:i + self.hop]])
            f, r = self.rasgo(buf)
            F.append(f)
            R.append(r)
        return np.array(F), np.array(R)

    def cargar_ref(self):
        try:
            self.ref = np.load(REF_SONIDO)["ref"]
        except (OSError, KeyError, ValueError):
            self.ref = None

    # --- grabación de la muestra
    def empezar_grabacion(self):
        with self.lock:
            self.grabando = []
            self.id_grabacion = getattr(self, "id_grabacion", 0) + 1
            return self.id_grabacion

    def terminar_grabacion(self, id_grabacion=None):
        with self.lock:
            if id_grabacion is not None and id_grabacion != self.id_grabacion:
                return
            datos, self.grabando = self.grabando, None
        if datos is None:
            return
        if not datos or self.rate is None:
            self.app.eventos.put(("ref_error", "No llegó audio. ¿Hay sonido saliendo por los altavoces/auriculares?"))
            return
        x = np.concatenate(datos)
        F, R = self.rasgos_offline(x)
        if len(R) < 15 or R.max() < 1e-3:
            self.app.eventos.put(("ref_error", "La grabación está en silencio. Sube el volumen del juego e inténtalo de nuevo."))
            return
        suave = np.convolve(R, np.ones(5) / 5, mode="same")
        pico = int(np.argmax(suave))
        umbral = 0.2 * suave[pico]
        inicio = pico
        while inicio > 0 and suave[inicio - 1] > umbral:
            inicio -= 1
        inicio = max(0, inicio - 2)
        fin = min(len(F), inicio + self.MAX_REF)
        if fin - inicio < 10:
            inicio = max(0, fin - 10)
        fondo_sel = np.ones(len(F), bool)
        fondo_sel[inicio:fin] = False
        fondo = (np.median(F[fondo_sel], axis=0) if fondo_sel.sum() >= 5
                 else np.percentile(F, 10, axis=0))
        ref = F[inicio:fin] - fondo
        np.savez(REF_SONIDO, ref=ref)
        clip = x[inicio * self.hop:fin * self.hop]
        with wave.open(REF_SONIDO_WAV, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self.rate)
            w.writeframes((np.clip(clip, -1, 1) * 32767).astype(np.int16).tobytes())
        self.ref = ref
        self.app.eventos.put(("ref_ok", f"Muestra de sonido guardada ({len(ref) * 20} ms)."))

    # --- bucle principal
    def run(self):
        try:
            import pyaudiowpatch as pa
        except ImportError:
            self.estado = "falta PyAudioWPatch (ejecuta iniciar.bat)"
            return
        while True:
            p = stream = None
            try:
                p = pa.PyAudio()
                dev = p.get_default_wasapi_loopback()
                canales = max(1, int(dev["maxInputChannels"]))
                rate = int(dev["defaultSampleRate"])
                self.preparar(rate)
                stream = p.open(format=pa.paFloat32, channels=canales, rate=rate, input=True,
                                input_device_index=dev["index"], frames_per_buffer=self.hop)
                self.estado = "escuchando: " + dev["name"].replace(" [Loopback]", "")
                self.bucle(stream, canales)
            except Exception as e:  # cambio de dispositivo, etc. -> reintentar
                self.estado = f"error de audio, reintentando ({e.__class__.__name__})"
                time.sleep(2)
            finally:
                try:
                    if stream:
                        stream.close()
                    if p:
                        p.terminate()
                except Exception:
                    pass

    def bucle(self, stream, canales):
        buf = np.zeros(self.win, np.float32)
        anillo = deque(maxlen=self.MAX_REF)
        rms_anillo = deque(maxlen=self.MAX_REF)
        fondo = None
        armado = True
        while True:
            raw = stream.read(self.hop, exception_on_overflow=False)
            x = np.frombuffer(raw, np.float32).reshape(-1, canales).mean(axis=1)
            with self.lock:
                if self.grabando is not None:
                    self.grabando.append(x.copy())
                    if sum(len(c) for c in self.grabando) >= self.app.cfg["deteccion"]["segundos_grabacion"] * self.rate:
                        threading.Thread(target=self.terminar_grabacion, daemon=True).start()
            buf = np.concatenate([buf[len(x):], x])[-self.win:]
            f, r = self.rasgo(buf)
            # fondo: sigue rápido hacia abajo, lento hacia arriba
            if fondo is None:
                fondo = f.copy()
            else:
                a = np.where(f > fondo, 0.004, 0.05)
                fondo += a * (f - fondo)
            anillo.append(f)
            rms_anillo.append(r)
            ref = self.ref
            if ref is None or len(anillo) < len(ref):
                self.score = 0.0
                continue
            vivo = np.array(list(anillo)[-len(ref):]) - fondo
            s = zscore_corr(vivo, ref)
            if max(list(rms_anillo)[-len(ref):]) < 0.002:
                s = 0.0
            self.score = max(0.0, s)
            umbral = self.app.cfg["deteccion"]["umbral_sonido"]
            if armado and s >= umbral:
                armado = False
                self.app.eventos.put(("detectado", "sonido", s))
            elif s < umbral - 0.1:
                armado = True


# ----------------------------------------------------------------- pantalla
class DetectorPantalla(threading.Thread):
    """Compara una zona fija de la pantalla con la captura de referencia."""

    def __init__(self, app):
        super().__init__(daemon=True)
        self.app = app
        self.score = 0.0
        self.estado = "sin zona"
        self.plantilla = None
        self.cargar_ref()

    def cargar_ref(self):
        zona = self.app.estado.get("zona")
        try:
            img = Image.open(REF_ZONA).convert("L")
            self.plantilla = self.reducir(np.asarray(img, np.float32))
            self.zona = zona
            self.estado = f"vigilando zona {zona[2]}x{zona[3]} px"
        except (OSError, TypeError, IndexError):
            self.plantilla = None
            self.estado = "sin zona (captúrala)"

    @staticmethod
    def reducir(g):
        # baja resolución para que pequeños cambios no importen y vaya rápido
        while g.shape[0] * g.shape[1] > 20000:
            h, w = g.shape[0] // 2 * 2, g.shape[1] // 2 * 2
            g = g[:h, :w].reshape(h // 2, 2, w // 2, 2).mean(axis=(1, 3))
        return g

    def run(self):
        import mss
        armado = True
        with mss.mss() as sct:
            while True:
                time.sleep(0.12)
                plantilla = self.plantilla
                if plantilla is None or not self.app.cfg["deteccion"]["pantalla_activa"]:
                    self.score = 0.0
                    continue
                l, t, w, h = self.zona
                try:
                    shot = np.asarray(sct.grab({"left": l, "top": t, "width": w, "height": h}), np.float32)
                except Exception:
                    time.sleep(1)
                    continue
                g = self.reducir(shot[:, :, 2] * 0.299 + shot[:, :, 1] * 0.587 + shot[:, :, 0] * 0.114)
                if g.shape != plantilla.shape:
                    continue
                s = max(0.0, zscore_corr(g, plantilla))
                self.score = s
                umbral = self.app.cfg["deteccion"]["umbral_pantalla"]
                if armado and s >= umbral:
                    armado = False
                    self.app.eventos.put(("detectado", "pantalla", s))
                elif s < umbral - 0.1:
                    armado = True


# ----------------------------------------------------------------- app
class App:
    KEY = "#A07912"  # color "transparente" (casi igual al borde para esquinas limpias)

    def __init__(self):
        self.cfg = mezclar(DEFAULT_CONFIG, leer_json(CONFIG_PATH, {}))
        escribir_json(CONFIG_PATH, self.cfg)
        self.estado = leer_json(ESTADO_PATH, {"conteo": 0})
        self.conteo = int(self.estado.get("conteo", 0))
        self.eventos = queue.Queue()
        self.ultimo_conteo = 0.0
        self.ultimas = {}
        self.ultimo_evento = "—"
        self.flash_hasta = 0.0
        self.grabando_hasta = 0.0
        self.ajustes = None
        self._img_cache = {}

        self.root = tk.Tk()
        self.root.title("Contador de Cofres")
        self.root.overrideredirect(True)
        self.root.config(bg=self.KEY)
        self.root.attributes("-transparentcolor", self.KEY)
        self.root.attributes("-topmost", self.cfg["ventana"]["siempre_encima"])
        self.label = tk.Label(self.root, bd=0, bg=self.KEY, highlightthickness=0)
        self.label.pack()
        self.root.geometry(f"+{self.cfg['ventana']['x']}+{self.cfg['ventana']['y']}")

        self.label.bind("<ButtonPress-1>", self._drag_ini)
        self.label.bind("<B1-Motion>", self._drag_mov)
        self.label.bind("<ButtonRelease-1>", self._drag_fin)
        self.label.bind("<Button-3>", self._menu)

        self.var_sonido = tk.BooleanVar(value=self.cfg["deteccion"]["sonido_activo"])
        self.var_pantalla = tk.BooleanVar(value=self.cfg["deteccion"]["pantalla_activa"])
        self.var_encima = tk.BooleanVar(value=self.cfg["ventana"]["siempre_encima"])

        self.audio = DetectorSonido(self)
        self.pantalla = DetectorPantalla(self)
        self.audio.start()
        self.pantalla.start()

        self._atajos_previos = {}
        self.redibujar()
        self.guardar_conteo()
        self.root.after(30, self._tick)

    # --- dibujo -----------------------------------------------------------
    def _fuente(self, size):
        d = self.cfg["diseno"]
        for f in (ruta(d.get("fuente", "")), "ariblk.ttf", "seguibl.ttf", "arialbd.ttf"):
            try:
                return ImageFont.truetype(f, size)
            except OSError:
                continue
        return ImageFont.load_default()

    def _imagen(self, w, h):
        key = (self.cfg["diseno"]["imagen"], w, h)
        if key not in self._img_cache:
            try:
                im = Image.open(ruta(self.cfg["diseno"]["imagen"])).convert("RGBA")
                self._img_cache = {key: im.resize((w, h), Image.LANCZOS)}
            except OSError:
                self._img_cache = {key: None}
        return self._img_cache[key]

    def render(self):
        d = self.cfg["diseno"]
        ss = 2
        k = float(d["escala"]) * ss
        W, H = round(d["ancho"] * k), round(d["alto"] * k)
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        dr = ImageDraw.Draw(img)
        bw = d["grosor_borde"] * k
        grabando = time.time() < self.grabando_hasta
        fondo = d["color_fondo"]
        if time.time() < self.flash_hasta:
            c = Image.new("RGB", (1, 1), fondo).getpixel((0, 0))
            fondo = tuple(min(255, int(v + (255 - v) * 0.35)) for v in c)
        borde = "#E0312B" if grabando else d["color_borde"]
        dr.rounded_rectangle([bw / 2, bw / 2, W - 1 - bw / 2, H - 1 - bw / 2],
                             radius=d["radio"] * k, fill=fondo, outline=borde, width=max(1, round(bw)))
        chest = self._imagen(round(d["imagen_ancho"] * k), round(d["imagen_alto"] * k))
        if chest is not None:
            img.alpha_composite(chest, (round(d["imagen_x"] * k), round(d["imagen_y"] * k)))
        texto = str(self.conteo)
        x0 = d["numero_x"] * k
        x1 = W - (d["grosor_borde"] + d["numero_margen_derecho"]) * k
        alto_max = H - 2 * (d["grosor_borde"] + 6) * k
        size = d["numero_tamano"] * k
        while True:
            font = self._fuente(max(8, int(size)))
            bx = font.getbbox(texto)
            if (bx[2] - bx[0] <= x1 - x0 and bx[3] - bx[1] <= alto_max) or size < 10:
                break
            size *= 0.94
        tw, th = bx[2] - bx[0], bx[3] - bx[1]
        x = x0 + (x1 - x0 - tw) / 2 - bx[0]
        y = (H - th) / 2 - bx[1]
        dr.text((x, y), texto, font=font, fill=d["color_numero"])
        if grabando:
            r = 7 * k
            dr.ellipse([W - bw - 4 * k - 2 * r, bw + 4 * k, W - bw - 4 * k, bw + 4 * k + 2 * r], fill="#E0312B")
        img = img.resize((W // ss, H // ss), Image.LANCZOS)
        bg = Image.new("RGBA", img.size, self.KEY)
        bg.alpha_composite(img)
        return bg.convert("RGB")

    def redibujar(self):
        self._photo = ImageTk.PhotoImage(self.render())
        self.label.config(image=self._photo)

    # --- conteo -----------------------------------------------------------
    def cambiar(self, delta=None, valor=None, flash=True):
        self.conteo = max(0, valor if valor is not None else self.conteo + delta)
        if flash and (delta or 0) > 0:
            self.flash_hasta = time.time() + 0.18
            self.root.after(200, self.redibujar)
        self.guardar_conteo()
        self.redibujar()

    def guardar_conteo(self):
        self.estado["conteo"] = self.conteo
        escribir_json(ESTADO_PATH, self.estado)
        try:
            with open(TXT_PATH, "w", encoding="utf-8") as f:
                f.write(str(self.conteo))
        except OSError:
            pass

    def detectado(self, fuente, score):
        det = self.cfg["deteccion"]
        if not det["sonido_activo" if fuente == "sonido" else "pantalla_activa"]:
            return
        ahora = time.time()
        self.ultimas[fuente] = ahora
        if ahora - self.ultimo_conteo < det["espera_segundos"]:
            return
        if det["modo"] == "ambos":
            otra = "pantalla" if fuente == "sonido" else "sonido"
            if ahora - self.ultimas.get(otra, -1e9) > det["ventana_ambos_segundos"]:
                return
            fuente = "sonido + pantalla"
        self.ultimo_conteo = ahora
        self.ultimas.clear()
        self.ultimo_evento = f"{time.strftime('%H:%M:%S')} · {fuente} ({score:.2f})"
        self.cambiar(+1)

    # --- bucle ------------------------------------------------------------
    def _tick(self):
        try:
            while True:
                ev = self.eventos.get_nowait()
                if ev[0] == "detectado":
                    self.detectado(ev[1], ev[2])
                elif ev[0] in ("ref_ok", "ref_error"):
                    self.grabando_hasta = 0
                    self.redibujar()
                    self.aviso(ev[1], error=ev[0] == "ref_error")
        except queue.Empty:
            pass
        self._revisar_atajos()
        self.root.after(30, self._tick)

    def _revisar_atajos(self):
        gaks = ctypes.windll.user32.GetAsyncKeyState
        acciones = {"sumar": lambda: self.cambiar(+1), "restar": lambda: self.cambiar(-1),
                    "grabar_sonido": self.grabar_sonido, "capturar_zona": self.capturar_zona}
        for nombre, accion in acciones.items():
            vks = parse_atajo(self.cfg["atajos"].get(nombre, ""))
            if not vks:
                continue
            abajo = all(gaks(v) & 0x8000 for v in vks)
            if abajo and not self._atajos_previos.get(nombre):
                accion()
            self._atajos_previos[nombre] = abajo

    def aviso(self, texto, error=False):
        """Mensaje pequeño junto al contador que se cierra solo."""
        t = tk.Toplevel(self.root)
        t.overrideredirect(True)
        t.attributes("-topmost", True)
        tk.Label(t, text=texto, bg="#7A2A20" if error else "#3B2A08", fg="white",
                 font=("Segoe UI", 10, "bold"), padx=10, pady=6, wraplength=360, justify="left").pack()
        t.update_idletasks()
        t.geometry(f"+{self.root.winfo_x()}+{self.root.winfo_y() + self.root.winfo_height() + 6}")
        t.after(4000, t.destroy)

    # --- grabar sonido ----------------------------------------------------
    def grabar_sonido(self):
        if self.audio.grabando is not None:
            return
        seg = self.cfg["deteccion"]["segundos_grabacion"]
        gid = self.audio.empezar_grabacion()
        self.grabando_hasta = time.time() + seg + 2
        self.redibujar()
        self.aviso(f"Grabando {seg:.0f} s… ¡Abre un cofre AHORA!")
        # por si no llega audio (silencio total), cerrar igualmente
        self.root.after(int((seg + 2) * 1000),
                        lambda: threading.Thread(target=self.audio.terminar_grabacion, args=(gid,), daemon=True).start())

    # --- capturar zona ----------------------------------------------------
    def capturar_zona(self):
        import mss
        with mss.mss() as sct:
            mon = sct.monitors[0]
            shot = sct.grab(mon)
        full = Image.frombytes("RGB", shot.size, shot.rgb)
        L, T = mon["left"], mon["top"]
        top = tk.Toplevel(self.root)
        top.overrideredirect(True)
        top.attributes("-topmost", True)
        top.geometry(f"{full.width}x{full.height}+{L}+{T}")
        cv = tk.Canvas(top, width=full.width, height=full.height, highlightthickness=0, cursor="crosshair")
        cv.pack()
        oscuro = Image.blend(full, Image.new("RGB", full.size, "black"), 0.45)
        foto = ImageTk.PhotoImage(oscuro)
        cv.create_image(0, 0, image=foto, anchor="nw")
        cv._foto = foto
        cx = (0 - L) + 40
        cy = (0 - T) + 40
        cv.create_text(cx, cy, anchor="nw", fill="white", font=("Segoe UI", 16, "bold"),
                       text="Arrastra un rectángulo sobre lo que aparece al abrir un cofre "
                            "(p. ej. el aviso de «Buscar»).   Esc = cancelar")
        sel = {"x": 0, "y": 0, "r": None, "img": None}

        def ini(e):
            sel["x"], sel["y"] = e.x, e.y

        def mov(e):
            x0, y0 = min(sel["x"], e.x), min(sel["y"], e.y)
            x1, y1 = max(sel["x"], e.x), max(sel["y"], e.y)
            if sel["r"]:
                cv.delete(sel["r"])
                cv.delete(sel["img"])
            if x1 - x0 > 1 and y1 - y0 > 1:
                sel["ph"] = ImageTk.PhotoImage(full.crop((x0, y0, x1, y1)))
                sel["img"] = cv.create_image(x0, y0, image=sel["ph"], anchor="nw")
            sel["r"] = cv.create_rectangle(x0, y0, x1, y1, outline="#FFD23F", width=2)

        def fin(e):
            x0, y0 = min(sel["x"], e.x), min(sel["y"], e.y)
            x1, y1 = max(sel["x"], e.x), max(sel["y"], e.y)
            top.destroy()
            if x1 - x0 < 8 or y1 - y0 < 8:
                self.aviso("Zona demasiado pequeña. Prueba otra vez.", error=True)
                return
            full.crop((x0, y0, x1, y1)).save(REF_ZONA)
            self.estado["zona"] = [L + x0, T + y0, x1 - x0, y1 - y0]
            escribir_json(ESTADO_PATH, self.estado)
            self.pantalla.cargar_ref()
            self.aviso("Zona guardada. Ajusta la sensibilidad en «Calibración» si hace falta.")

        cv.bind("<ButtonPress-1>", ini)
        cv.bind("<B1-Motion>", mov)
        cv.bind("<ButtonRelease-1>", fin)
        top.bind("<Escape>", lambda e: top.destroy())
        top.focus_force()

    # --- ventana ----------------------------------------------------------
    def _drag_ini(self, e):
        self._dx, self._dy = e.x, e.y

    def _drag_mov(self, e):
        self.root.geometry(f"+{self.root.winfo_x() + e.x - self._dx}+{self.root.winfo_y() + e.y - self._dy}")

    def _drag_fin(self, e):
        self.cfg["ventana"]["x"], self.cfg["ventana"]["y"] = self.root.winfo_x(), self.root.winfo_y()
        self.guardar_cfg()

    def guardar_cfg(self):
        self.cfg["deteccion"]["sonido_activo"] = self.var_sonido.get()
        self.cfg["deteccion"]["pantalla_activa"] = self.var_pantalla.get()
        self.cfg["ventana"]["siempre_encima"] = self.var_encima.get()
        escribir_json(CONFIG_PATH, self.cfg)

    def _menu(self, e):
        a = self.cfg["atajos"]
        m = tk.Menu(self.root, tearoff=0)
        m.add_command(label="+1 cofre", accelerator=a["sumar"], command=lambda: self.cambiar(+1))
        m.add_command(label="−1 cofre", accelerator=a["restar"], command=lambda: self.cambiar(-1))
        m.add_command(label="Poner número…", command=self.poner_numero)
        m.add_command(label="Reiniciar a 0", command=self.reiniciar)
        m.add_separator()
        m.add_command(label="Grabar sonido del cofre", accelerator=a["grabar_sonido"], command=self.grabar_sonido)
        m.add_command(label="Capturar zona de pantalla", accelerator=a["capturar_zona"], command=self.capturar_zona)
        m.add_command(label="Calibración y ajustes…", command=self.abrir_ajustes)
        m.add_separator()
        m.add_checkbutton(label="Detectar por sonido", variable=self.var_sonido, command=self.guardar_cfg)
        m.add_checkbutton(label="Detectar por pantalla", variable=self.var_pantalla, command=self.guardar_cfg)
        m.add_checkbutton(label="Siempre encima", variable=self.var_encima, command=self._encima)
        m.add_separator()
        m.add_command(label="Recargar diseño (config.json)", command=self.recargar)
        m.add_command(label="Abrir carpeta", command=lambda: subprocess.Popen(["explorer", BASE]))
        m.add_command(label="Salir", command=self.salir)
        m.tk_popup(e.x_root, e.y_root)

    def _encima(self):
        self.root.attributes("-topmost", self.var_encima.get())
        self.guardar_cfg()

    def poner_numero(self):
        n = simpledialog.askinteger("Contador de Cofres", "Número de cofres:", parent=self.root,
                                    initialvalue=self.conteo, minvalue=0)
        if n is not None:
            self.cambiar(valor=n, flash=False)

    def reiniciar(self):
        if messagebox.askyesno("Contador de Cofres", "¿Poner el contador a 0?", parent=self.root):
            self.cambiar(valor=0, flash=False)

    def recargar(self):
        self.cfg = mezclar(DEFAULT_CONFIG, leer_json(CONFIG_PATH, {}))
        self._img_cache = {}
        self.var_sonido.set(self.cfg["deteccion"]["sonido_activo"])
        self.var_pantalla.set(self.cfg["deteccion"]["pantalla_activa"])
        self.var_encima.set(self.cfg["ventana"]["siempre_encima"])
        self.root.attributes("-topmost", self.var_encima.get())
        self.redibujar()

    def salir(self):
        self.guardar_cfg()
        self.guardar_conteo()
        self.root.destroy()

    # --- ajustes / calibración -------------------------------------------
    def abrir_ajustes(self):
        if self.ajustes and self.ajustes.winfo_exists():
            self.ajustes.lift()
            return
        det = self.cfg["deteccion"]
        w = self.ajustes = tk.Toplevel(self.root)
        w.title("Calibración – Contador de Cofres")
        w.attributes("-topmost", True)
        w.resizable(False, False)
        BG, FG, ORO = "#2A2116", "#F4E9D3", "#D39E37"
        w.config(bg=BG, padx=16, pady=12)
        fuente = ("Segoe UI", 10)
        negrita = ("Segoe UI", 11, "bold")

        def lbl(parent, txt, **kw):
            kw.setdefault("fg", FG)
            kw.setdefault("font", fuente)
            return tk.Label(parent, text=txt, bg=BG, anchor="w", **kw)

        def guardar(*_):
            det["umbral_sonido"] = round(v_us.get(), 2)
            det["umbral_pantalla"] = round(v_up.get(), 2)
            det["espera_segundos"] = round(v_esp.get(), 1)
            det["modo"] = v_modo.get()
            self.guardar_cfg()

        v_modo = tk.StringVar(value=det["modo"])
        lbl(w, "Cuándo contar un cofre", font=negrita).pack(fill="x")
        for val, txt in (("cualquiera", "Cuando lo detecte el sonido O la pantalla"),
                         ("ambos", "Solo cuando lo detecten los dos a la vez (más preciso)")):
            tk.Radiobutton(w, text=txt, value=val, variable=v_modo, command=guardar, bg=BG, fg=FG,
                           selectcolor=BG, activebackground=BG, activeforeground=FG, font=fuente,
                           anchor="w").pack(fill="x")

        barras = {}

        def seccion(titulo, var_on, umbral, cmd_btn, txt_btn, clave):
            f = tk.Frame(w, bg=BG, pady=8)
            f.pack(fill="x")
            tk.Frame(f, bg="#4A3B22", height=1).pack(fill="x", pady=(0, 8))
            cab = tk.Frame(f, bg=BG)
            cab.pack(fill="x")
            tk.Checkbutton(cab, text=titulo, variable=var_on, command=self.guardar_cfg, bg=BG, fg=FG,
                           selectcolor=BG, activebackground=BG, activeforeground=FG, font=negrita).pack(side="left")
            tk.Button(cab, text=txt_btn, command=cmd_btn, bg=ORO, fg="#2A1A00", relief="flat",
                      font=("Segoe UI", 9, "bold"), padx=8).pack(side="right")
            estado = lbl(f, "", fg="#BFAF8F")
            estado.pack(fill="x")
            cv = tk.Canvas(f, width=380, height=18, bg="#3A2E1C", highlightthickness=0)
            cv.pack(pady=(6, 2))
            valor = lbl(f, "")
            valor.pack(fill="x")
            var_u = tk.DoubleVar(value=umbral)
            tk.Scale(f, from_=0.3, to=0.98, resolution=0.01, orient="horizontal", variable=var_u,
                     label="Umbral (más alto = más estricto)", command=guardar, length=380, bg=BG, fg=FG,
                     troughcolor="#3A2E1C", highlightthickness=0, activebackground=ORO).pack()
            barras[clave] = (cv, valor, estado, var_u)
            return var_u

        v_us = seccion("Sonido", self.var_sonido, det["umbral_sonido"], self.grabar_sonido,
                       f"Grabar muestra ({self.cfg['atajos']['grabar_sonido']})", "sonido")
        v_up = seccion("Pantalla", self.var_pantalla, det["umbral_pantalla"], self.capturar_zona,
                       f"Capturar zona ({self.cfg['atajos']['capturar_zona']})", "pantalla")

        tk.Frame(w, bg="#4A3B22", height=1).pack(fill="x", pady=(4, 8))
        v_esp = tk.DoubleVar(value=det["espera_segundos"])
        tk.Scale(w, from_=0.5, to=10, resolution=0.5, orient="horizontal", variable=v_esp, command=guardar,
                 label="Espera mínima entre cofres (segundos)", length=380, bg=BG, fg=FG,
                 troughcolor="#3A2E1C", highlightthickness=0, activebackground=ORO).pack()
        ult = lbl(w, "")
        ult.pack(fill="x", pady=(8, 0))
        picos = {"sonido": [0.0, 0.0], "pantalla": [0.0, 0.0]}

        def refrescar():
            if not w.winfo_exists():
                return
            ahora = time.time()
            for clave, det_obj in (("sonido", self.audio), ("pantalla", self.pantalla)):
                cv, valor, estado, var_u = barras[clave]
                s = det_obj.score
                pk = picos[clave]
                if s >= pk[0] or ahora - pk[1] > 1.5:
                    pk[0], pk[1] = s, ahora
                cv.delete("all")
                cv.create_rectangle(0, 0, 380 * min(1, s), 18, fill="#6FCF5A" if s >= var_u.get() else ORO, width=0)
                cv.create_line(380 * pk[0], 0, 380 * pk[0], 18, fill="white")
                ux = 380 * var_u.get()
                cv.create_line(ux, 0, ux, 18, fill="#E0312B", width=2)
                valor.config(text=f"Coincidencia ahora: {s:.2f}   (pico reciente {pk[0]:.2f})")
                tiene = (det_obj.ref is not None) if clave == "sonido" else (det_obj.plantilla is not None)
                falta = ("sin muestra: pulsa «Grabar muestra» y abre un cofre" if clave == "sonido"
                         else "sin zona: pulsa «Capturar zona» con el aviso en pantalla")
                estado.config(text=det_obj.estado if tiene else falta)
            ult.config(text=f"Último cofre detectado: {self.ultimo_evento}")
            w.after(100, refrescar)

        refrescar()


def main():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    App().root.mainloop()


if __name__ == "__main__":
    main()
