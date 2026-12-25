FROM node:22-slim AS build
WORKDIR /app
COPY package*.json ./
RUN npm ci
COPY . .
ENV API_URL=http://api:8000
RUN npm run build

FROM node:22-slim
WORKDIR /app
ENV NODE_ENV=production API_URL=http://api:8000
COPY --from=build /app ./
CMD ["npm", "run", "start", "--", "--hostname", "0.0.0.0"]
