// =============================================================================
//  Jenkinsfile: OAN Campaigns (Frappe app). One multibranch pipeline, the same shape as the
//  other OAN Frappe services.
//
//  main     -> build the image (Frappe v16 with oan_auth_service, oan_messaging_service and
//              oan_campaigns), push it, package the charts, deploy the `campaigns` release to the
//              dev cluster (ci/deploy-helm.sh) and, when the API or its gateway values changed, the
//              gateway routes (ci/deploy-gateway.sh).
//  staging  -> the same, with helm/environments/staging and the staging kubeconfig.
//  other    -> nothing (pull requests are tested by GitHub Actions).
//
//  Tag: <__version__>-<branch>.<build>, e.g. 0.1.0-main.12 (image tag = chart version).
//
//  Agent needs: docker (+buildx), aws cli v2, git, helm. Deploy agent (label oan-ci-deploy): helm,
//  kubectl and a route to the cluster API.
//  Credentials (Jenkins):
//    AWS_ACCOUNT_ID                  string: the account of the image registry (ECR)
//    oan-campaigns-git               username + token with read access to the private repositories
//                                    (this one and Centre-for-Open-Societal-Systems/oan_messaging_service)
//    oan-dev-kubeconfig              file: kubeconfig of the dev deployer
//    oan-qa-kubeconfig               file: kubeconfig of the staging deployer
//  `aws ecr get-login-password` uses the agent's AWS identity, which needs ECR push on ECR_REPO.
//
//  The connector: this build installs Centre-for-Open-Societal-Systems/oan_messaging_service, which keeps the
//  gateway failure fields (oan_failure_code, oan_provider_status) the statistics read.
// =============================================================================
pipeline {
  agent any

  options {
    timestamps()
    disableConcurrentBuilds()
    buildDiscarder(logRotator(numToKeepStr: '30'))
    timeout(time: 60, unit: 'MINUTES')
  }

  environment {
    AWS_REGION          = 'ap-south-1'
    FRAPPE_PATH         = 'https://github.com/frappe/frappe'
    FRAPPE_BRANCH       = 'v16.56.0'
    ECR_REPO            = 'eoan/oan-campaigns/campaigns-service'
    CAMPAIGNS_NAMESPACE = 'campaigns'
    AUTH_REPO           = 'https://github.com/Centre-for-Open-Societal-Systems/oan_auth_service.git'
    AUTH_BRANCH         = 'develop'
    CONNECTOR_REPO      = 'github.com/Centre-for-Open-Societal-Systems/oan_messaging_service.git'
    CONNECTOR_BRANCH    = 'develop'
    CAMPAIGNS_REPO      = 'github.com/Centre-for-Open-Societal-Systems/oan_campaign_manager_service.git'
  }

  stages {
    stage('Resolve') {
      when { anyOf { branch 'main'; branch 'staging' } }
      steps {
        script {
          def version = sh(returnStdout: true, script: "sed -n 's/^__version__ = \"\\(.*\\)\"/\\1/p' oan_campaigns/__init__.py").trim()
          env.IMMUTABLE_TAG = "${version}-${env.BRANCH_NAME}.${env.BUILD_NUMBER}"
          env.DEPLOY_ENV = env.BRANCH_NAME == 'staging' ? 'staging' : 'dev'
          echo "branch=${env.BRANCH_NAME} tag=${env.IMMUTABLE_TAG} env=${env.DEPLOY_ENV}"
        }
      }
    }

    stage('Build and push image') {
      when { anyOf { branch 'main'; branch 'staging' } }
      steps {
        withCredentials([
          string(credentialsId: 'AWS_ACCOUNT_ID', variable: 'AWS_ACCOUNT_ID'),
          usernamePassword(credentialsId: 'oan-campaigns-git', usernameVariable: 'GIT_USER', passwordVariable: 'GIT_TOKEN'),
        ]) {
          sh '''#!/usr/bin/env bash
            set -euo pipefail
            REGISTRY="${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"
            IMAGE_URI="${REGISTRY}/${ECR_REPO}"
            COMMIT="$(git rev-parse HEAD)"

            # apps.json goes to the build as a BuildKit secret: the token is used to clone and is
            # not kept in any image layer. The file is removed at the end.
            umask 077
            APPS_JSON="$(mktemp)"
            trap 'rm -f "${APPS_JSON}"' EXIT
            python3 -c 'import json, os, sys; a = "https://%s:%s@" % (os.environ["GIT_USER"], os.environ["GIT_TOKEN"]); json.dump([{"url": os.environ["AUTH_REPO"], "branch": os.environ["AUTH_BRANCH"]}, {"url": a + os.environ["CONNECTOR_REPO"], "branch": os.environ["CONNECTOR_BRANCH"]}, {"url": a + os.environ["CAMPAIGNS_REPO"], "branch": os.environ["BRANCH_NAME"]}], open(sys.argv[1], "w"))' "${APPS_JSON}"

            rm -rf frappe_docker
            git clone --depth 1 https://github.com/frappe/frappe_docker.git frappe_docker
            ( cd frappe_docker && DOCKER_BUILDKIT=1 docker buildx build \
                --build-arg FRAPPE_PATH="${FRAPPE_PATH}" \
                --build-arg FRAPPE_BRANCH="${FRAPPE_BRANCH}" \
                --secret id=apps_json,src="${APPS_JSON}" \
                --label org.opencontainers.image.revision="${COMMIT}" \
                --tag "${IMAGE_URI}:${IMMUTABLE_TAG}" \
                --tag "${IMAGE_URI}:${BRANCH_NAME}-latest" \
                --file images/layered/Containerfile \
                --load . )

            aws ecr get-login-password --region "${AWS_REGION}" | docker login --username AWS --password-stdin "${REGISTRY}"
            aws ecr describe-repositories --region "${AWS_REGION}" --repository-names "${ECR_REPO}" >/dev/null 2>&1 \
              || aws ecr create-repository --region "${AWS_REGION}" --repository-name "${ECR_REPO}" >/dev/null
            docker push "${IMAGE_URI}:${IMMUTABLE_TAG}"
            docker push "${IMAGE_URI}:${BRANCH_NAME}-latest"
            # Scoped clean-up only; never prune a shared agent.
            docker rmi "${IMAGE_URI}:${IMMUTABLE_TAG}" "${IMAGE_URI}:${BRANCH_NAME}-latest" || true
          '''
        }
      }
    }

    stage('Package charts') {
      when { anyOf { branch 'main'; branch 'staging' } }
      steps {
        sh 'bash ci/package-chart.sh'
        stash name: 'built-charts', includes: 'built-chart/**,built-gateway-chart/**'
      }
    }

    stage('Deploy') {
      when { beforeAgent true; anyOf { branch 'main'; branch 'staging' } }
      agent { label 'oan-ci-deploy' }
      options { timeout(time: 45, unit: 'MINUTES') }
      steps {
        checkout scm
        unstash 'built-charts'
        withCredentials([file(credentialsId: env.BRANCH_NAME == 'staging' ? 'oan-qa-kubeconfig' : 'oan-dev-kubeconfig', variable: 'KUBECONFIG')]) {
          sh 'bash ci/deploy-helm.sh'
        }
      }
    }

    stage('Deploy gateway') {
      when {
        beforeAgent true
        anyOf {
          branch 'staging'
          allOf {
            branch 'main'
            anyOf {
              changeset 'apisix/**'
              changeset 'openapi/**'
              changeset 'helm/environments/dev/oan-campaigns-gateway.yaml'
            }
          }
        }
      }
      agent { label 'oan-ci-deploy' }
      options { timeout(time: 15, unit: 'MINUTES') }
      steps {
        checkout scm
        unstash 'built-charts'
        withCredentials([file(credentialsId: env.BRANCH_NAME == 'staging' ? 'oan-qa-kubeconfig' : 'oan-dev-kubeconfig', variable: 'KUBECONFIG')]) {
          sh 'bash ci/deploy-gateway.sh'
        }
      }
    }
  }
}
