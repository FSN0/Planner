# Imagen de pruebas con navegador (Chromium + Playwright) sobre la de tests.
#   docker build -t saas-test-e2e -f tests/e2e/Dockerfile tests/e2e
# Se ejecuta igual que la suite normal (misma BD de test), p. ej.:
#   docker run --rm --network <red> -v /opt/saas:/app:ro -w /app -e TEST_DATABASE_URL=... \
#     -v /tmp/shots:/shots saas-test-e2e python -m pytest tests/e2e -q
# Las capturas quedan en /shots. Sin Playwright instalado, tests/e2e se salta solo.
FROM saas-test
USER root
RUN pip install --no-cache-dir playwright==1.47.0 && python -m playwright install --with-deps chromium
