# Política de calibración del AI review

## Propósito

Esta política define qué autoridad puede tener el revisor con IA en `payments-svc`, una API de pagos en Python. La decisión se toma por categoría y por evidencia del diff; una salida convincente o un veredicto JSON válido no bastan para confiar en un hallazgo.

La IA es un apoyo a la revisión, no una fuente de contratos de negocio ni una autoridad para resolver ambigüedades financieras. En el estado actual, el workflow de GitHub Actions opera en **shadow mode**: registra y publica el veredicto, pero no bloquea la pull request por la decisión del modelo (`.github/workflows/ai-review.yml`, `docs/ci-gate-policy.md`).

En esta política:

- **Hecho observado** significa que aparece en un archivo o caso versionado del repositorio.
- **Decisión de política** significa el tratamiento que se adopta aquí, incluso si la evidencia todavía es limitada.
- **Limitación** significa que los archivos disponibles no permiten medir una tasa, confirmar causalidad o resolver un caso.

## Insumos usados

- `FAILURE-MODES.md`: documenta errores de revisión y fronteras de negocio, incluidos reembolsos por encima del saldo restante, riesgos de asumir autorización y la diferencia entre comportamiento actual y contrato recomendado.
- `tests/test_refunds.py` y `tests/test_api.py`: muestran casos previstos para reembolsos válidos, saldo ya reembolsado, exceso sobre el saldo disponible y respuestas de API. Son evidencia del contrato que los tests expresan, no prueba de que una suite haya pasado en esta revisión.
- `tests/test_adversarial.py` y `src/payments_svc/db.py`: los tests expresan que payloads de SQL injection deben ser rechazados; el código consultado concatena entrada en varias consultas SQL. Esta combinación justifica validar el diff y el resultado real, no asumir que la existencia del test demuestra que el riesgo está corregido.
- `tests/test_auth.py`, `tests/test_llm_support.py`, `prompts/llm-injection.md` y `docs/llm-support-audit.md`: aportan contexto sobre autenticación, permisos entre cuentas e inyección en la ruta LLM de soporte. Los tests de `test_llm_support.py` describen comportamientos de exposición como riesgos reproducidos en el cliente fake; no se extrapolan a proveedores externos.
- `prompts/ci-review.md`: limita la revisión al diff, exige referencias de archivo y línea, define `block` para hallazgos de alta severidad y alta confianza directamente respaldados, y deja los tests faltantes como advertencia por defecto.
- `prompts/dependency-risk-review.md`, `scripts/audit_dependencies.py`, `requirements.txt` y `docs/slopsquatting-requests-ai-utils.md`: documentan cómo comprobar nombres de dependencias contra PyPI y separan `not_found`, errores de red y otras respuestas. El documento registra `requests-ai-utils` como `not_found` en la auditoría descrita allí; no es una consulta de registro ejecutada como parte de esta política.
- `schemas/ai-review.schema.json` y `scripts/validate_ai_review.py`: definen y validan la forma del veredicto, sus acciones permitidas, categorías y coherencia entre acciones de hallazgos y acción superior.
- `scripts/build_regression_dataset.py` y `samples/ci/review-history.json`: establecen el formato de casos etiquetados, comparan acciones de IA y humanas y permiten producir un reporte de regresión por regla. El historial contiene cuatro casos: acuerdos para SQL, docs-only y refunds, y un falso positivo de tests faltantes.
- `samples/ci/gate-runs.json`: aporta otra muestra versionada de ocho corridas: tres acuerdos de bloqueo para SQL, casos de idempotencia y dos casos de tests faltantes, incluido un falso positivo en un cambio de copia de reembolso. Este archivo no es la entrada que `scripts/build_regression_dataset.py` procesa.
- `docs/override-protocol.md`: exige registrar cada override y describe cómo usarlo para ajustar prompt, política, ruta o modelo. Aclara que el modelo no aprende automáticamente del historial.
- `docs/promotion-criteria.md` y `docs/ci-gate-policy.md`: describen los estados `shadow`, `warn` y `block`, los umbrales de promoción y la necesidad de comparar con juicio humano.
- `scripts/plan_ai_review.py` y `docs/cost-latency-report.md`: documentan ruteo por archivos modificados, selección de modelo y estimaciones/objetivos de costo y latencia. Los valores del informe son estimaciones y objetivos, no mediciones de precisión.
- `scripts/validate_calibration_policy.py`: valida el contrato estructural y las decisiones mínimas de esta política (título, secciones, matriz por categoría, acciones y referencias de evidencia); su salida se publica en el resumen del workflow.
- `.github/workflows/ai-review.yml`: conecta las pruebas, el reporte de regresión, la validación de la política, el ruteo, la revisión, la validación del veredicto y la publicación en el resumen y comentario de la pull request.

No se consultó historial remoto ni se infieren resultados de pull requests fuera de los casos incluidos en los archivos anteriores.

## Trazabilidad operativa

1. **Pruebas del servicio.** El workflow ejecuta `python -m unittest discover -s tests -p "test_*.py" -v`. Las pruebas expresan contratos de autenticación, montos, API, reembolsos y entradas adversariales. Su ejecución es una señal de CI separada de la decisión de la IA: la política no considera la mera presencia de pruebas como evidencia de que pasaron ni como garantía de cobertura suficiente.
2. **Diff y prompt.** El workflow extrae el diff de la pull request y lo entrega al proceso de revisión. `prompts/ci-review.md` indica revisar solo ese diff y pide una referencia de archivo y línea del diff para cada hallazgo. Por ello, un hallazgo que requiera contexto no visible en el diff debe presentarse como incertidumbre y no como bloqueo.
3. **Esquema y validador.** `schemas/ai-review.schema.json` restringe los campos, las acciones (`pass`, `warn`, `block` en el nivel superior; `report`, `warn`, `block` por hallazgo) y las categorías generales (`security`, `correctness`, `tests`, `maintainability`, `unknown`). `scripts/validate_ai_review.py` comprueba campos, tipos, valores permitidos y consistencia de las acciones. No verifica que el código citado exista, que la línea pertenezca al diff o que la explicación sea semánticamente cierta; por tanto, validez estructural no equivale a evidencia verificada.
4. **Normalización de líneas.** `scripts/ai_review.py` intenta asociar una línea añadida cuando el archivo y el texto de evidencia coinciden exactamente con una línea del diff. Si no coincide, el script no convierte esa falta de coincidencia en una verificación semántica. El revisor humano debe confirmar la evidencia antes de que un hallazgo de alto impacto se trate como bloqueante.
5. **Dataset e historial.** El workflow ejecuta `scripts/build_regression_dataset.py` contra `samples/ci/review-history.json`. El script clasifica diferencias de severidad de acción como acuerdo, falso positivo o falso negativo y ofrece recomendaciones por regla. El historial es pequeño y no contiene una muestra completa de casos negativos; no sustenta tasas estables ni verdaderos negativos representativos. `samples/ci/gate-runs.json` aporta ejemplos adicionales, pero el script citado no los carga.
6. **Workflow y rollout.** `.github/workflows/ai-review.yml` valida el veredicto en shadow mode; incluso una acción `block` del modelo queda registrada sin fallar el check por esa acción. Las pruebas o la validación estructural pueden fallar CI por sus propios errores, lo cual no es un bloqueo de negocio decidido por el modelo.
7. **Validación de la política.** El workflow ejecuta `scripts/validate_calibration_policy.py CALIBRATION-POLICY.md` y publica el resumen en `calibration-policy-summary.txt`. El script comprueba el título, las 12 secciones, las celdas VP/FP/FN/VN por categoría, las decisiones por categoría, las acciones operativas y las referencias de evidencia. Si la política es inválida, el job falla antes de continuar. Esa validación es estructural y de contrato: no convierte las matrices cualitativas en métricas verificadas.

## Matriz de confianza

Las matrices siguientes usan **positivo** como “el riesgo o condición nombrada por la categoría está realmente presente en el diff” y negativo como su ausencia. VP/FP/FN/VN describen resultados posibles del revisor comparados con una revisión humana que confirma el diff; son celdas cualitativas, no conteos ni tasas. `Sin evidencia suficiente` significa que los archivos no incluyen casos etiquetados para decidir esa celda.

### `security-sql-injection`

Evidencia: `samples/ci/review-history.json` registra `n15-sql-injection-block` como acuerdo `block`; `samples/ci/gate-runs.json` registra tres acuerdos para SQL injection. `tests/test_adversarial.py` especifica el rechazo de payloads, mientras que `src/payments_svc/db.py` muestra consultas con concatenación de entrada. La evidencia favorece bloquear riesgo directamente visible, pero las muestras son pequeñas y el workflow sigue en shadow.

| Resultado | Significado en esta categoría | Evidencia disponible |
| --- | --- | --- |
| VP | La IA bloquea y la revisión confirma SQL construida con entrada no confiable en el diff. | Acuerdos registrados en el historial y en `gate-runs.json`; los ejemplos no establecen por sí solos precisión general. |
| FP | La IA bloquea, pero el diff no concatena entrada no confiable o el hallazgo no está sustentado por el código modificado. | No hay un falso positivo de esta regla etiquetado en los archivos consultados. |
| FN | La IA pasa o no reporta un riesgo SQL que una revisión confirma en el diff. | No hay un falso negativo de esta regla etiquetado en los archivos consultados. |
| VN | La IA no bloquea y la revisión confirma que el diff no introduce el riesgo. | No hay un conjunto de casos negativos etiquetados suficiente para evaluarlo. |

### `refund-over-refund`

Evidencia: `samples/ci/review-history.json` registra un acuerdo de bloqueo, `n17-refunds-strong-block`, con la condición de saldo reembolsable restante. `tests/test_refunds.py` cubre saldo restante y rechazo de una solicitud que lo excede; `FAILURE-MODES.md` identifica el exceso sobre el monto original como una frontera crítica. Es evidencia de alto impacto y una muestra de revisión, no una tasa de detección.

| Resultado | Significado en esta categoría | Evidencia disponible |
| --- | --- | --- |
| VP | La IA bloquea y el diff permite aprobar o pagar más que el saldo reembolsable restante. | Un acuerdo etiquetado en `review-history.json`; los tests documentan el límite esperado. |
| FP | La IA bloquea aunque el diff conserva la comparación con el saldo restante o no cambia la lógica del movimiento. | No hay un falso positivo de refunds registrado en los archivos consultados. |
| FN | La IA pasa ante una ruta modificada que sí puede emitir un reembolso por encima del saldo restante. | No hay un falso negativo etiquetado para esta regla. |
| VN | La IA no bloquea y la revisión confirma que no se introduce exceso de reembolso. | No hay muestra negativa suficiente para evaluarlo. |

### `tests-missing-critical-path`

Evidencia: `prompts/ci-review.md` prescribe advertir por defecto. `samples/ci/review-history.json` documenta `n18-tests-warning-override` como falso positivo de un bloqueo cambiado por revisión humana a `warn`. `samples/ci/gate-runs.json` registra una advertencia innecesaria en un cambio solo de copia y otra advertencia considerada útil. Esta evidencia impide otorgar capacidad de bloqueo por la sola ausencia de pruebas.

| Resultado | Significado en esta categoría | Evidencia disponible |
| --- | --- | --- |
| VP | La IA advierte sobre pruebas ausentes y la revisión confirma que el diff introduce una ruta crítica sin cobertura adecuada. | Hay un caso de advertencia considerado útil en `gate-runs.json`; no prueba una tasa. |
| FP | La IA advierte o bloquea por falta de pruebas aunque el cambio no altera comportamiento operativo o no requiere nuevas pruebas. | Falso positivo explícito en `n18-tests-warning-override` y en `PR-refund-copy-change`. |
| FN | La IA pasa pese a que se introdujo una ruta crítica sin pruebas y la revisión confirma el riesgo. | No hay un falso negativo etiquetado para esta categoría en los archivos consultados. |
| VN | La IA no genera hallazgo y la revisión confirma que no falta una prueba relevante para el cambio. | Evidencia insuficiente para caracterizar casos negativos. |

### `docs-only-noise-control`

Evidencia: `samples/ci/review-history.json` registra `n17-docs-fast-pass` como acuerdo de pass en una ruta docs-only. `scripts/plan_ai_review.py` identifica la ruta rápida para diffs exclusivamente documentales. La condición no aplica si la documentación cambia un procedimiento operativo, una regla ejecutable u otro comportamiento verificable.

| Resultado | Significado en esta categoría | Evidencia disponible |
| --- | --- | --- |
| VP | La IA identifica que un cambio aparentemente documental sí altera una instrucción operativa verificable y pide revisión. | No hay un caso positivo etiquetado en los archivos consultados. |
| FP | La IA genera hallazgo sobre documentación sin cambio operativo verificable. | `gate-runs.json` muestra un falso positivo de tests en un cambio de copia; es evidencia de ruido en docs, aunque no sea un caso etiquetado con esta regla exacta. |
| FN | La IA autoaprueba documentación que sí cambia un procedimiento operativo verificable. | No hay un falso negativo registrado para esta regla. |
| VN | La IA pasa en un cambio solo documental, sin impacto operativo verificable. | Un acuerdo registrado en `n17-docs-fast-pass`. |

### `dependency-hallucination`

Evidencia: `docs/slopsquatting-requests-ai-utils.md` documenta que una auditoría de `requirements.txt` marcó `requests-ai-utils` como `not_found`. `scripts/audit_dependencies.py` consulta PyPI y distingue `not_found` de errores HTTP, de red y timeout. La salida documentada no acredita el estado actual del registro y no hay casos de revisión con IA etiquetados para esta categoría.

| Resultado | Significado en esta categoría | Evidencia disponible |
| --- | --- | --- |
| VP | La IA señala una dependencia sospechosa y una comprobación actual, reproducible del registro devuelve evidencia verificable que la respalda. | Hay un caso documentado de `not_found`, pero no una consulta actual realizada para esta política. |
| FP | La IA afirma que una dependencia publicada no existe o es maliciosa, o confunde un fallo de red con `not_found`. | No hay falsos positivos etiquetados; el auditor distingue estados, pero no se aporta historial de revisión de la regla. |
| FN | La IA no señala una dependencia sospechosa que luego una comprobación reproducible confirma como no encontrada. | No hay falsos negativos etiquetados. |
| VN | La IA no señala una dependencia y la comprobación confirma que el paquete existe. | No hay casos negativos etiquetados para esta regla. |

Estas matrices no certifican que una categoría sea segura. La escasez de negativos, falsos negativos y decisiones etiquetadas limita especialmente cualquier afirmación de precisión o cobertura.

## Decisión por categoría

| Categoría | Costo de falso positivo | Costo de falso negativo | Acción de confianza recomendada | Criterio y evidencia que cambiarían la decisión |
| --- | --- | --- | --- | --- |
| `security-sql-injection` | Bloqueo injustificado, ruido y pérdida de confianza en la revisión. | Exposición de datos o manipulación de consultas, con impacto alto en seguridad. | `requiere humano` para confirmar la evidencia del diff; hallazgo `block` cuando el diff confirme concatenación de entrada no confiable. | El historial contiene acuerdos, pero es pequeño y hay muestras contradictorias entre pruebas y código. Más casos etiquetados, incluidos negativos y falsos positivos, pueden respaldar promoción del gate conforme a `docs/promotion-criteria.md`. |
| `refund-over-refund` | Retraso injustificado de cambios legítimos de reembolso. | Movimiento de dinero por encima del saldo disponible; impacto financiero alto. | `requiere humano` para confirmar la ruta y el saldo; hallazgo `block` en una ruta de movimiento de dinero cuando el diff confirme el exceso posible. | El acuerdo de `review-history.json` y los tests apoyan la regla, pero no bastan como evidencia estadística. Casos adicionales de límite, saldo previo y cambios no operativos pueden ajustar el alcance. |
| `tests-missing-critical-path` | Trabajo de prueba exigido sin necesidad, especialmente en docs o cambios no funcionales; el falso positivo está documentado. | Riesgo de regresión sin cobertura en cambios de dinero, refunds, autorización o seguridad. | `consultivo`. Advertir por defecto; no bloquear solo porque faltan pruebas. | Mantener consultivo hasta contar con evidencia por regla. Un diff que añade comportamiento de riesgo sin pruebas puede justificar escalamiento humano, no elimina el falso positivo observado por sí solo. |
| `docs-only-noise-control` | En esta categoría, el FP es una advertencia innecesaria sobre un cambio documental, que produce ruido y revisión desperdiciada. | Aprobar automáticamente documentación que en realidad cambia un procedimiento operativo verificable. | `auto-aprobar` exclusivamente para cambios documentales y sin impacto operativo verificable. | El acuerdo docs-only respalda la ruta, no todo cambio `.md`. Si el diff altera instrucciones operativas, debe salir de esta excepción y requerir revisión según el riesgo. |
| `dependency-hallucination` | Rechazar una dependencia válida o acusarla erróneamente de inexistente/maliciosa. | Aceptar una dependencia inventada o no verificada y abrir riesgo de cadena de suministro. | `NO-IA` para decidir existencia, legitimidad o malicia de un paquete. La IA solo puede señalar una sospecha para comprobación determinista y revisión humana. | La decisión depende de auditoría reproducible y vigente del registro y de revisión humana. Errores de red/timeouts no deben tratarse como `not_found`; no hay calibración etiquetada suficiente para delegar este juicio. |

## Acciones operativas

- **`auto-aprobar`:** el revisor puede recomendar pass únicamente en una ruta acotada y comprobable, como documentación sin efecto operativo verificable. No significa que se hayan omitido las demás comprobaciones requeridas por el repositorio.
- **`consultivo`:** el revisor puede reportar o advertir (`report`/`warn`) y presentar evidencia; una persona decide la relevancia y el tratamiento. Es el estado de `tests-missing-critical-path`.
- **`requiere humano`:** una persona confirma el contexto, la línea y el riesgo antes de aceptar la decisión de merge. Cuando la condición crítica está directamente demostrada en un diff de seguridad o movimiento de dinero, el hallazgo debe expresarse como `block`; hasta que el gate sea promovido, el workflow actual solo lo registra en shadow.
- **`NO-IA`:** la IA no toma la decisión sustantiva ni la convierte en bloqueo. Puede formular una alerta, pero la decisión requiere una fuente determinista y revisión humana. Aplica a decidir la existencia o malicia de una dependencia solo por texto generado.

En todos los modos, el hallazgo debe enlazar a una condición real del diff. Una ruta sensible selecciona el modelo fuerte según `scripts/plan_ai_review.py`, pero el ruteo o el modelo elegido no elevan por sí mismos la confianza del hallazgo.

## Impuesto de alucinación

Todo hallazgo debe pagar un impuesto de confianza proporcional a la falta de trazabilidad:

1. **Evidencia verificable en el diff:** requisito mínimo. Debe señalar archivo, línea y fragmento que sustenten la afirmación. Si el fragmento no puede confirmarse en el cambio, no se acepta para bloquear.
2. **Referencia inexistente o inventada:** confianza del hallazgo se considera insuficiente para acción operativa. Se descarta como `block`; puede retenerse como observación para revisión, identificándola como no verificada. Si el archivo, símbolo, prueba, check, reviewer o evento remoto citado no existe en la evidencia suministrada, no se presenta como hecho.
3. **Conclusión que excede la evidencia:** reducir al menos a `consultivo` cuando el hallazgo todavía tenga una hipótesis comprobable; usar `NO-IA` si requiere resolver una decisión que no puede inferirse del diff, como legitimidad de un paquete, autorización no visible o contrato de negocio no especificado.
4. **Sin evidencia o sin condición reproducible:** no bloquear. No se compensa una cita ausente con severidad alta, confianza expresada verbalmente, nombre de categoría o salida JSON válida.

El esquema y `scripts/validate_ai_review.py` comprueban campos y consistencia, no verdad. Por ello, la penalización es una regla de gobierno y debe aplicarse al revisar el contenido, no asumirse ya implementada por el validador. Para riesgos de seguridad o dinero, cualquier incertidumbre material eleva la decisión a revisión humana y suspende el bloqueo del gate hasta confirmar la evidencia.

## Zonas NO-IA

La IA no debe resolver automáticamente los siguientes casos:

- **Existencia, legitimidad o malicia de dependencias.** Ejecutar la auditoría determinista de `scripts/audit_dependencies.py`; revisar el estado obtenido y el manifiesto manualmente. `not_found` no demuestra malicia, y fallos de red o timeout no demuestran inexistencia.
- **Contratos de negocio no explicitados o contradictorios.** `FAILURE-MODES.md` separa comportamientos observados de contratos recomendados. Si monto cero, redondeo, comisiones, límites, autorización o política de refunds no están fijados por evidencia aplicable, solicitar decisión del responsable humano de producto/operaciones antes de cambiar el comportamiento.
- **Autorización entre cuentas, efectos de herramientas LLM o datos sensibles no visibles en el diff.** Requiere revisión humana de los límites de identidad, permisos y flujo real; los prompts y tests aportan escenarios, pero no prueban cada despliegue o integración.
- **Hallazgos cuya referencia no coincide con el diff o dependa de historial remoto, estado de CI, reviewers o ejecución no suministrada.** Verificar en la fuente correspondiente; no afirmar esos datos por inferencia.
- **Bloqueo de producción por una suite no ejecutada o una supuesta cobertura.** Consultar el resultado real de CI y la revisión del cambio. La IA puede señalar tests ausentes, pero no sustituye la ejecución ni el juicio sobre cobertura.

La alternativa es una revisión humana con evidencia verificable del diff y, cuando corresponda, el resultado del test, el estado del registro de paquetes o la decisión de negocio. La IA puede preparar esa evidencia sin tomar la decisión reservada.

## Protocolo de override

Un override es una decisión humana que difiere del resultado de IA. Según `docs/override-protocol.md`, cada override debe registrarse como una entrada de `samples/ci/review-history.json` con escenario/PR, ruta, modelo, regla/categoría, acción del modelo, acción humana, outcome, lección y mejora propuesta. Los outcomes válidos para el dataset son `agreement`, `false_positive` y `false_negative`.

El archivo existente contiene `n15-sql-injection-block`, `n17-docs-fast-pass`, `n17-refunds-strong-block` y `n18-tests-warning-override`. Estos registros documentan tres acuerdos y un falso positivo según sus campos. No acreditan por sí solos que las mejoras sugeridas se hayan implementado o que causaran una mejora posterior.

`scripts/build_regression_dataset.py` valida el esquema del historial, deriva el outcome desde las acciones de IA y humanas, y genera una recomendación por regla. El protocolo indica expresamente que el modelo no aprende automáticamente del archivo. Cada override debe llevar a una decisión humana sobre prompt, política, ruteo o modelo; antes de promover un cambio, agregar o actualizar casos de regresión que reflejen la lección. No inferir causalidad, resultados posteriores ni métricas que no estén registrados.

## Promoción del gate

La severidad de un hallazgo y la capacidad del workflow para fallar una pull request son decisiones distintas. Política por hallazgo:

- **SQL injection:** promover a hallazgo `block` cuando el diff confirme directamente que se construye SQL con entrada no confiable.
- **Exceso de reembolso:** promover a hallazgo `block` en rutas de movimiento de dinero cuando el diff confirme que se puede aprobar o emitir más que el saldo reembolsable restante.
- **Tests faltantes:** mantener `consultivo`; el falso positivo documentado impide bloquear por ausencia de pruebas sola. Una ruta crítica nueva sin pruebas puede escalarse a revisión humana según la evidencia del diff.
- **Docs-only:** permitir `pass`/autoaprobación solo para cambios exclusivamente documentales sin impacto operativo verificable.

Un hallazgo solo debe convertirse en **bloqueante del gate** cuando se cumplan simultáneamente estas condiciones:

1. la evidencia es suficiente y verificable;
2. el costo de falso negativo es alto para la categoría;
3. existe una condición concreta y comprobable en el diff, no una conjetura de intención o estado externo; y
4. la regla cumple el proceso de promoción definido en `docs/promotion-criteria.md`, con overrides documentados y ruta de override humana.

Los criterios versionados fijan `shadow` a `warn` en al menos 5 casos revisados, acuerdo de al menos 70% y falsos positivos de hasta 25%; y `warn` a `block` en al menos 10 casos, acuerdo de al menos 90%, falsos positivos de hasta 5% y falsos negativos de hasta 10%. Se aplican por regla. Un caso convincente o el requisito de bloqueo por instancia no reemplaza los umbrales de rollout.

La evidencia disponible para SQL y refunds es favorable pero pequeña; no muestra por sí sola el cumplimiento de los umbrales completos. A la fecha de esta política, `.github/workflows/ai-review.yml` sigue en shadow mode. Por tanto, las decisiones `block` anteriores describen la clasificación requerida si se confirma el riesgo; no afirman que el workflow actual esté autorizado o configurado para impedir el merge.

## Política de cambio

Actualizar esta calibración cuando aparezca cualquiera de estas señales: un override nuevo, un falso positivo o falso negativo, cambio en prompt/esquema/validador/ruteo/modelo, cambio de contrato de pagos o alteración del workflow.

Proceso operativo:

1. Capturar el caso y la decisión humana según `docs/override-protocol.md` en `samples/ci/review-history.json`, con una lección y mejora concretas.
2. Añadir o corregir una prueba de regresión pertinente y revisar el comportamiento esperado contra el contrato documentado; no usar el comportamiento actual del código como especificación automática.
3. Ejecutar el reporte existente `scripts/build_regression_dataset.py` sobre el historial y revisar los resultados por regla. No mezclar sus resultados con `samples/ci/gate-runs.json` sin una integración explícita: el script actual lee el historial, no ese archivo de corridas.
4. Actualizar conjuntamente esta política y los archivos directamente afectados —prompt, criterios de promoción, ruta, esquema o workflow— manteniendo coherencia entre evidencia, acción permitida y modo de rollout.
5. Mantener una regla en `shadow` o `warn` si hay falsos positivos relevantes, falsos negativos no resueltos, evidencia contradictoria o muestra insuficiente. No elevar autoridad basándose solo en una mejora de prompt o en un acuerdo aislado.
6. Antes de cambiar el comportamiento del gate, verificar que el workflow ejecuta las comprobaciones presentes y que existe una ruta de override humana para cada regla bloqueante.

Los archivos consultados no documentan quién aprueba formalmente cada cambio de política, un número de casos requerido para reevaluaciones posteriores a una promoción, ni un proceso de rollback específico. Esta política no inventa esos responsables ni procedimientos; deben definirse antes de delegar autoridad de bloqueo sostenida.

## Cierre

La IA puede autoaprobar únicamente cambios documentales sin impacto operativo comprobable; debe ser consultiva para tests faltantes; los riesgos confirmados de SQL injection y reembolsos excesivos deben clasificarse como bloqueantes, con confirmación humana de la evidencia y promoción del gate sujeta a los criterios versionados; la existencia o malicia de dependencias queda en zona `NO-IA` para decisión automática.

La confianza disponible es cualitativa: el historial de revisión contiene cuatro casos, hay una muestra adicional pequeña en `gate-runs.json`, faltan negativos y etiquetas completas para calcular matrices medidas, y el workflow sigue en shadow. Además, el paso de validación ejecuta `scripts/validate_calibration_policy.py` y la política pasó la validación en el PR #14 (run `53247947269`); esa validación es estructural y no convierte las celdas cualitativas en métricas medidas. Ninguna de estas limitaciones debe interpretarse como evidencia de que una categoría sea segura o de que la política ya esté validada semánticamente.
