FROM node:26-trixie-slim AS source
WORKDIR /web
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .

FROM source AS test
CMD ["npm", "test"]

FROM source AS build
RUN npm run build

FROM nginx:1.31-alpine AS service
ENV NGINX_ENVSUBST_FILTER=_TOKEN$
COPY nginx.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /web/dist /usr/share/nginx/html
