"""Color del modo directo (es2command) para el Epson Perfection V39 II.

- Gamma: el escáner aplica gamma 1.8 (gammaMode 4, igual que Epson Scan 2) y se le envían tablas LINEALES:
  Epson Scan 2 manda tablas con niveles automáticos (recorta por debajo de 38 y por encima de 228); aquí no se
  recorta nada para conservar todo el rango (los niveles los ajusta ScanStudio después, de forma reversible).
- Matriz de color: la que Epson Scan 2 envía para el sensor CIS de este modelo (copiada de su registro)."""

GAMMA_MODE_18 = 4
LINEAR_TABLE = list(range(256))
COLOR_MATRIX = [1.0899, 0.0242, -0.1141, 0.0337, 1.1088, -0.1425, 0.0213, -0.2518, 1.2305]
