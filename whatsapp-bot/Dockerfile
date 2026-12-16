FROM node:22-slim

ENV NODE_ENV=production
WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund

COPY src src

# /data/auth guarda a sessão do WhatsApp (volume nomeado): criado aqui com o dono certo para o container rodar sem root e read_only.
RUN mkdir -p /data/auth && chown -R node:node /data
USER node
EXPOSE 3000

CMD ["node", "src/index.js"]
