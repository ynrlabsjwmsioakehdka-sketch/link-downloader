# Uses the Kotlin compiler that the pinned Gradle wrapper already downloaded.
$ErrorActionPreference = "Stop"
Push-Location (Join-Path $PSScriptRoot '..\..')
try {
    $gradleHome = if ($env:GRADLE_USER_HOME) { $env:GRADLE_USER_HOME } else { "$env:USERPROFILE\.gradle" }
    $distribution = (Select-String -Path android/gradle/wrapper/gradle-wrapper.properties -Pattern 'gradle-\d+(\.\d+)+-bin').Matches.Value
    $lib = (Get-ChildItem "$gradleHome\wrapper\dists\$distribution" -Recurse -File -Filter 'kotlin-compiler-embeddable*.jar' | Select-Object -First 1).DirectoryName
    if (!$lib) { throw "Run the Gradle wrapper first." }
    $stdlib = (Get-ChildItem $lib -Filter 'kotlin-stdlib-*.jar' | Where-Object Name -Match '^kotlin-stdlib-\d' | Select-Object -First 1).FullName
    if (!$stdlib) { throw "Kotlin standard library missing from Gradle distribution." }
    $src = 'android/app/src/main/java/com/videodl/app'
    New-Item -ItemType Directory -Force -Path 'android/build/qa' | Out-Null
    $jar = 'android/build/qa/android-contract.jar'
    & java -Xmx384m -cp "$lib\*" org.jetbrains.kotlin.cli.jvm.K2JVMCompiler -no-stdlib -no-reflect -classpath "$stdlib" -d "$jar" "$src/WorkIdentity.kt" "$src/ProgressGate.kt" "$src/UpdatePackage.kt" android/qa/UpdateCheck.kt android/qa/ContractCheck.kt
    if ($LASTEXITCODE) { throw "Failed to compile JVM checks" }
    & java -cp "$jar;$stdlib" com.videodl.app.ContractCheckKt
    if ($LASTEXITCODE) { throw "Failed JVM checks" }
} finally {
    Pop-Location
}
