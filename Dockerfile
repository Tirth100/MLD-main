# ---------- Build stage: compile the Java backend ----------
FROM eclipse-temurin:17-jdk AS build
WORKDIR /app

COPY lib ./lib
COPY src ./src

RUN mkdir -p bin && javac -encoding UTF-8 -cp "lib/postgresql-42.7.3.jar:src" -d bin \
    src/main/Main.java src/api/*.java src/report/*.java src/service/*.java src/database/*.java

# ---------- Runtime stage: small JRE image ----------
FROM eclipse-temurin:17-jre
WORKDIR /app

COPY --from=build /app/lib ./lib
COPY --from=build /app/bin ./bin

# Run as an unprivileged user
RUN useradd --system --uid 10001 mld && chown -R mld /app
USER mld

# DigitalOcean App Platform routes traffic to this port (http_port in .do/app.yaml)
ENV PORT=8080
# Fit the JVM inside the 512 MB Basic container and report UTC times
ENV JAVA_TOOL_OPTIONS="-XX:MaxRAMPercentage=70 -XX:+UseSerialGC -XX:+ExitOnOutOfMemoryError -Duser.timezone=UTC -Dfile.encoding=UTF-8"
EXPOSE 8080

CMD ["java", "-cp", "lib/postgresql-42.7.3.jar:bin", "main.Main"]
