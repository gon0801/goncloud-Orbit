# REPUTACION 01 / 0.2 — Sonda Apify (CERRADA: candidato no_verificado)

Fecha: 2026-09-07/08 UTC. Lead. Store + uso (gratis) y 3 corridas
minimas con go explicito del dueno 2026-09-08 (costo medido
$0.0008; usage 2.5691 → 2.5699 USD).

Sello: `web_wanderer/amazon-reviews-extractor` **no_verificado**
para v1: 0/6 ASINs propios con items, incluyendo control positivo
con 12 reviews historicas. A.3 sigue bloqueada (sin actor: no hay
texto Amazon en v1).

## Cuenta (verificado)

- Usuario `gon0801`, plan FREE: tope $5 USD/mes, 625 compute units.
- Gasto ciclo 08-27→09-26: **$2.57** (todo `PAID_ACTORS_PER_EVENT`
  del scraper MeLi diario). Resto estimado: ~$2.43.
- Corre a diario `devcake/mercadolibre-scraper` (SUCCEEDED 11:30 UTC,
  ~56s). 11/11 runs del historial son ese actor: **cero antecedente
  Amazon** en la cuenta.
- Punto para 0.5: D6 topea $10/mes pero el plan actual corta en $5.
  Gastar entre $5 y $10 exige subir de plan Apify.

## Candidatos (Store, verificado 2026-09-08)

| actor | precio | veredicto |
|---|---|---|
| `junglee/amazon-reviews-scraper` | $40/mes flat | DESCARTADO: 4x el tope D6 |
| `axesso_data/amazon-review-details-scraper` | pay-per-event (detalle por review ID) | COMPLEMENTO: necesita IDs previos, no descubre |
| `web_wanderer/amazon-reviews-extractor` | $0.0006→$0.0003 por review + pay-per-event compute | CANDIDATO: 396k runs, 4909 users, vivo hoy, "20+ regiones" |

## Tabla recurrencia×cobertura (HIPOTESIS hasta corrida minima)

Cobertura v1: 518 ASINs (342 MX + 176 US). Supuesto sin verificar:
el candidato acepta lista de ASINs y cobra solo reviews traidas
(R por ASIN) + compute menor.

| recurrencia | R=5 ($0.78/corrida) | R=10 ($1.55/corrida) |
|---|---|---|
| diaria x30 | $23.4 FUERA | $46.5 FUERA |
| semanal x4 | $3.1 DENTRO | $6.2 DENTRO justo |
| quincenal x2 | $1.6 DENTRO | $3.1 DENTRO |

Sin verificar: input real (nombres de campos, maxReviews),
¿trae rating/count del producto o solo reviews?, id estable por
review (requisito de dedup A.3), compute pay-per-event por corrida,
cobertura .com.mx vs .com.

## Corridas minimas (con go 2026-09-08)

Actor `gFtgG31RZJYlphznm`, input `{"products": [urls /dp/ASIN]}`.
(descubierto por 400s gratuitos: `products` requerido, no
`startUrls`; sin inputSchema publicado.)

| run | ASINs MX | resultado |
|---|---|---|
| `in8aiL5P8bw4tKN2j` | B0849JWYD8 | SUCCEEDED 15s, 0.002 CU, dataset 0 items |
| `jrGmgM3l4P1aTHPih` | B0849KPBG9, B0849LPW2V, B0849MTQ1D | SUCCEEDED, 0.0026 CU, 0 items |
| `DNJ9ZZyL7Y5qd4xvv` | B0BXHS56ZH (12 reviews en backup jun-2026), B0B372XLPN | SUCCEEDED, 0.0033 CU, 0 items; B0B372XLPN da 404 (producto muerto) |

El actor detecta bien `(ASIN, MX, es)` pero solo busca image/video
reviews (log: "Getting image reviews ... No image review found") y
el mismo avisa que Amazon restringio text reviews (US; MX igualmente
vacio en la practica). Control directo por curl imposible (robot
check "automated access").

Veredicto: sin rating/count/texto por ASIN, este actor NO cumple el
contrato A.3. Evaluar otros actores (jdtpnjtp, maged120,
automation-lab, igview) queda como sonda futura con su propio go;
cada una cuesta centavos pero el patron sugiere restriccion general
de text reviews. v1 = Amazon Sin-verificar-declarado.
