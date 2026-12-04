# Contador de Cofres

Ventana flotante con el contador de cofres. Cuenta los cofres que abres en Fortnite **por sonido**, **por lo que se ve en pantalla** o a mano.

## Abrir
Haz doble clic en **`iniciar.bat`**. La primera vez instala 4 paquetes pequeños (unos 30 s). Necesitas Python 3.

> Pon Fortnite en **Pantalla completa en ventana**. En pantalla completa exclusiva el contador no se ve encima del juego y la captura de pantalla sale en negro.

## Primer uso (calibrar una vez)
1. **Sonido:** en partida, pulsa **F9** y abre un cofre en los 4 segundos siguientes. El borde se pone rojo mientras graba.
2. **Pantalla (opcional):** cuando aparezca algo que solo sale al abrir un cofre (por ejemplo el aviso de «Buscar»), pulsa **F10** y arrastra un rectángulo ajustado sobre eso.
3. Clic derecho → **Calibración y ajustes…** para ver en directo cuánto se parece cada cosa (de 0 a 1) y mover el umbral. Abre algunos cofres y deja el umbral un poco por debajo del pico que marcan.

Si cuenta de más, elige «Solo cuando lo detecten los dos a la vez» o sube el umbral.

## Controles
| Acción | Atajo |
|---|---|
| +1 / −1 | F8 / F7 |
| Grabar sonido del cofre | F9 |
| Capturar zona de pantalla | F10 |
| Mover | arrastrar con clic izquierdo |
| Menú (poner número, reiniciar, activar o desactivar la detección…) | clic derecho |

## Diseño
Todo está en `config.json`, sección `diseno`: colores, tamaño (`escala`), imagen, posición y tamaño del número. Después de cambiarlo, clic derecho → **Recargar diseño**.
- La fuente es Burbank Big Condensed Bold (`assets/fuente.otf`). Para cambiarla, pon otro archivo y cambia `fuente` en `config.json`. Si no existe, se usa Arial Black.
- `assets/cofre.png` es la imagen del cofre (sacada de tu PDF).

## Para OBS / stream
`contador.txt` siempre tiene el número actual. Úsalo como fuente de texto (leer desde archivo) o captura la ventana.

## Archivos
- `estado.json`: el conteo y la zona de pantalla.
- `assets/sonido_ref.wav`: la muestra grabada, por si quieres escucharla.

La app solo **lee** el audio y la pantalla. No toca el juego ni su memoria.
