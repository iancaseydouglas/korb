# korb
korb is an open-source CLI that diagnoses why a Kubernetes cluster is unhealthy or failing, across EKS, AKS, GKE, bare metal, and local clusters. Its knowledge lives in data files, rules and probes written as JSON Lines partials with CEL expressions, kept separate from a small Python engine. Status: design phase, proof of concept on kind coming soon.
